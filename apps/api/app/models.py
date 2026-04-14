from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Line(Base):
    __tablename__ = "lines"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    color: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)

    stations: Mapped[list["Station"]] = relationship("Station", back_populates="line")
    history_events: Mapped[list["HistoricalEvent"]] = relationship(
        "HistoricalEvent", back_populates="line"
    )


class Station(Base):
    __tablename__ = "stations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("lines.id"), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    borough: Mapped[str] = mapped_column(String(128), nullable=False)
    locality: Mapped[str] = mapped_column(String(128), nullable=False)
    opened: Mapped[str] = mapped_column(String(32), nullable=False)
    line_role: Mapped[str] = mapped_column(String(128), nullable=False)

    line: Mapped["Line"] = relationship("Line", back_populates="stations")
    history_events: Mapped[list["HistoricalEvent"]] = relationship(
        "HistoricalEvent", back_populates="station"
    )


class HistoricalEvent(Base):
    __tablename__ = "historical_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("lines.id"), nullable=False)
    station_id: Mapped[str] = mapped_column(ForeignKey("stations.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    date_label: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    line: Mapped["Line"] = relationship("Line", back_populates="history_events")
    station: Mapped["Station"] = relationship("Station", back_populates="history_events")

