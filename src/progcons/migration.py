from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import DateTime, func, insert, select, text

from .config import Settings
from .db import build_session_factory
from .models import Base
from .publishing import backfill_publications

JSON_COLUMNS: dict[str, tuple[str, ...]] = {
    "article_analyses": ("result_json", "evidence_json"),
    "topic_analyses": ("result_json", "verification_json"),
    "article_framing_analyses": ("result_json",),
    "comment_analyses": ("result_json",),
    "topic_opinion_analyses": ("result_json",),
    "topic_analysis_artifacts": ("bundle_json", "article_framings_json"),
    "topic_polarization_metrics": ("components_json",),
}


def _normalized_row(table, row) -> dict:
    payload = dict(row)
    for column in table.columns:
        value = payload.get(column.name)
        if (
            isinstance(column.type, DateTime)
            and isinstance(value, datetime)
            and value.tzinfo is None
        ):
            payload[column.name] = value.replace(tzinfo=UTC)
    return payload


def _reset_postgresql_sequences(connection) -> None:
    preparer = connection.dialect.identifier_preparer
    for table in Base.metadata.sorted_tables:
        if "id" not in table.c:
            continue
        table_name = table.name.replace("'", "''")
        quoted_table = preparer.quote(table.name)
        connection.execute(
            text(
                "SELECT setval("
                f"pg_get_serial_sequence('{table_name}', 'id'), "
                f"COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {quoted_table}"
            )
        )


def _validate_json(target_engine) -> list[str]:
    errors: list[str] = []
    with target_engine.connect() as connection:
        for table_name, columns in JSON_COLUMNS.items():
            table = Base.metadata.tables[table_name]
            for row in connection.execute(select(table)):
                mapping = row._mapping
                for column in columns:
                    try:
                        json.loads(mapping[column])
                    except (TypeError, json.JSONDecodeError) as exc:
                        errors.append(f"{table_name}.id={mapping['id']} {column}: {exc}")
    return errors


def migrate_database(
    source_url: str,
    target_url: str,
    settings: Settings,
    *,
    batch_size: int = 500,
    allow_sqlite_target_for_tests: bool = False,
) -> dict:
    if source_url == target_url:
        raise ValueError("source와 target DATABASE_URL이 같습니다.")
    if not source_url.startswith("sqlite"):
        raise ValueError("source는 SQLite URL이어야 합니다.")
    if not target_url.startswith("postgresql") and not allow_sqlite_target_for_tests:
        raise ValueError("target은 PostgreSQL URL이어야 합니다.")

    source_factory = build_session_factory(source_url)
    target_factory = build_session_factory(target_url)
    source_engine = source_factory.kw["bind"]
    target_engine = target_factory.kw["bind"]
    copied: dict[str, int] = {}

    for table in Base.metadata.sorted_tables:
        with source_engine.connect() as source_connection:
            source_count = source_connection.scalar(select(func.count()).select_from(table)) or 0
        with target_engine.connect() as target_connection:
            target_count = target_connection.scalar(select(func.count()).select_from(table)) or 0
        if source_count == 0:
            copied[table.name] = 0
            continue
        if target_count == source_count:
            copied[table.name] = source_count
            continue
        if target_count != 0:
            raise RuntimeError(
                f"target의 {table.name} 테이블이 비어 있지 않습니다: "
                f"source={source_count}, target={target_count}"
            )

        offset = 0
        while offset < source_count:
            with source_engine.connect() as source_connection:
                rows = list(
                    source_connection.execute(
                        select(table).order_by(table.c.id).offset(offset).limit(batch_size)
                    ).mappings()
                )
            if not rows:
                break
            with target_engine.begin() as target_connection:
                target_connection.execute(
                    insert(table),
                    [_normalized_row(table, row) for row in rows],
                )
            offset += len(rows)
        copied[table.name] = offset

    if target_engine.dialect.name == "postgresql":
        with target_engine.begin() as connection:
            _reset_postgresql_sequences(connection)

    target_settings = settings.model_copy(update={"database_url": target_url})
    backfill = backfill_publications(target_factory, target_settings)
    json_errors = _validate_json(target_engine)
    if json_errors:
        raise RuntimeError("JSON 검증 실패: " + "; ".join(json_errors[:10]))

    verified: dict[str, dict[str, int]] = {}
    for table in Base.metadata.sorted_tables:
        with source_engine.connect() as source_connection:
            source_count = source_connection.scalar(select(func.count()).select_from(table)) or 0
        with target_engine.connect() as target_connection:
            target_count = target_connection.scalar(select(func.count()).select_from(table)) or 0
        verified[table.name] = {"source": source_count, "target": target_count}
        if target_count < source_count:
            raise RuntimeError(
                f"행 개수 검증 실패: {table.name} source={source_count}, target={target_count}"
            )

    return {
        "copied": copied,
        "verified": verified,
        "backfill": backfill,
        "json_errors": 0,
    }
