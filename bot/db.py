from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    event,
    func,
)
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker

from .config import DATABASE_URL, TIMEZONE


class Base(DeclarativeBase):
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Group(Base):
    __tablename__ = "groups"
    id = Column(Integer, primary_key=True)
    timezone = Column(String, default=TIMEZONE, nullable=False)
    offsets = Column(JSON, default=lambda: [0], nullable=False)
    settings = relationship("Settings", uselist=False, cascade="all, delete-orphan")
    members = relationship("Member", cascade="all, delete-orphan")


class Settings(Base):
    __tablename__ = "channel_settings"
    group_id = Column(ForeignKey("groups.id"), primary_key=True)
    guild = Column(BigInteger, unique=True)
    discord = Column(BigInteger)
    telegram = Column(BigInteger, unique=True)
    enabled = Column(JSON, nullable=False)
    link = Column(String, unique=True)
    expires = Column(BigInteger)


class Member(Base):
    __tablename__ = "members"
    __table_args__ = (
        UniqueConstraint("group_id", "discord"),
        UniqueConstraint("group_id", "telegram"),
        UniqueConstraint("group_id", "email"),
    )
    id = Column(Integer, primary_key=True)
    group_id = Column(ForeignKey("groups.id"), nullable=False)
    name = Column(String, nullable=False)
    discord = Column(BigInteger)
    telegram = Column(BigInteger)
    email = Column(String)


class DM(Base):
    __tablename__ = "telegram_dm"
    id = Column(BigInteger, primary_key=True, autoincrement=False)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = {"sqlite_autoincrement": True}  # noqa: RUF012
    id = Column(Integer, primary_key=True)
    group_id = Column(ForeignKey("groups.id"), nullable=False)
    group = relationship(Group)
    title = Column(String, nullable=False)
    description = Column(String, default="")
    due = Column(BigInteger, nullable=False)
    recurrence = Column(String, default="none")
    anchor = Column(Integer)
    offsets = Column(JSON)
    channels = Column(JSON)
    status = Column(String, default="pending")
    processed = Column(Boolean, default=False, nullable=False)
    turn = Column(Integer, default=0)
    review = relationship("Review", uselist=False, cascade="all, delete-orphan")
    rotation = relationship(
        "Turn", order_by="Turn.position", cascade="all, delete-orphan"
    )

    @property
    def owner(self):
        return self.rotation[self.turn].member


class Review(Base):
    __tablename__ = "task_reviews"
    __table_args__ = {"sqlite_autoincrement": True}  # noqa: RUF012
    id = Column(Integer, primary_key=True)
    task_id = Column(ForeignKey("tasks.id"), unique=True, nullable=False)
    reported_at = Column(BigInteger, nullable=False)
    reporter = Column(BigInteger, nullable=False)


class Turn(Base):
    __tablename__ = "task_rotation"
    task_id = Column(ForeignKey("tasks.id"), primary_key=True)
    position = Column(Integer, primary_key=True)
    member_id = Column(ForeignKey("members.id"), nullable=False)
    member = relationship(Member)


class Delivery(Base):
    __tablename__ = "reminders_sent"
    __table_args__ = (UniqueConstraint("task_id", "due", "offset", "channel"),)
    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, nullable=False)
    due = Column(BigInteger, nullable=False)
    offset = Column(Integer, nullable=False)
    channel = Column(String, nullable=False)
    payload = Column(JSON, nullable=False)
    attempts = Column(Integer, default=0)
    retry_at = Column(BigInteger, index=True)
    state = Column(String, default="queued")


def database(url=DATABASE_URL):
    engine = create_engine(url)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def foreign_keys(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(engine)
