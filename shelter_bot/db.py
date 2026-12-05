from contextlib import asynccontextmanager

from sqlalchemy import event, inspect, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from shelter_bot.models import Admin, Base, Outbox


class Database:
    def __init__(self, url):
        self.url = url
        self.engine = create_async_engine(url, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.is_sqlite = self.engine.dialect.name == "sqlite"
        if self.is_sqlite:

            @event.listens_for(self.engine.sync_engine, "connect")
            def sqlite_settings(connection, _):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=15000")
                cursor.close()

    async def initialize(self, admin_ids=()):
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            binary_type = "BLOB" if self.is_sqlite else "BYTEA"
            for table, additions in {
                "bookings": {"confirmed_at": "TIMESTAMP", "created_at": "TIMESTAMP"},
                "volunteers": {"registered_at": "TIMESTAMP"},
                "dogs": {
                    "photo_data": binary_type,
                    "photo_mime": "VARCHAR(50)",
                    "photo_updated_at": "TIMESTAMP",
                },
            }.items():
                columns = await connection.run_sync(
                    lambda sync, name=table: {
                        column["name"] for column in inspect(sync).get_columns(name)
                    }
                )
                for column, sql_type in additions.items():
                    if column not in columns:
                        await connection.execute(
                            text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
                        )
            await connection.execute(
                update(Outbox)
                .where(Outbox.kind == "photos", Outbox.status == "PENDING")
                .values(status="DONE", last_error="VK отключён; фото загружаются через MAX.")
            )
        async with self.transaction() as session:
            for user_id in admin_ids:
                if not await session.scalar(select(Admin).where(Admin.max_user_id == user_id)):
                    session.add(Admin(max_user_id=user_id))

    @asynccontextmanager
    async def transaction(self):
        async with self.sessions() as session:
            try:
                if self.is_sqlite:
                    await session.execute(text("BEGIN IMMEDIATE"))
                else:
                    await session.begin()
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def close(self):
        await self.engine.dispose()
