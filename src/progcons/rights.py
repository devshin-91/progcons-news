"""Separate a private research deployment from synthetic and licensed deployments."""

from __future__ import annotations

from urllib.parse import urlsplit

from .config import Settings, SourceConfig


class RightsConfigurationError(ValueError):
    """Live data cannot be used under the current rights profile."""


def require_live_data(settings: Settings) -> None:
    if settings.rights_profile == "research":
        return
    if settings.rights_profile != "licensed" or not settings.rights_dataset_confirmed:
        raise RightsConfigurationError(
            "포트폴리오 모드에서는 실제 기사·댓글의 수집, DB 분석 및 게시를 실행하지 않습니다. "
            "가상 데이터 데모를 사용하세요. 허가된 별도 데이터셋을 운영할 때만 "
            "RIGHTS_PROFILE=licensed와 RIGHTS_DATASET_CONFIRMED=true를 설정하세요."
        )


def require_comment_rights(settings: Settings) -> None:
    require_live_data(settings)
    if settings.rights_profile == "licensed" and not settings.rights_comments_confirmed:
        raise RightsConfigurationError(
            "댓글의 수집·저장·AI 입력 허용 범위를 별도로 확인한 뒤 "
            "RIGHTS_COMMENTS_CONFIRMED=true를 설정하세요."
        )


def authorize_source(settings: Settings, source: SourceConfig) -> None:
    require_live_data(settings)
    if settings.rights_profile == "research":
        return
    if source.kind in {"naver", "daum", "google_news"}:
        raise RightsConfigurationError(
            f"{source.id}: 집계 검색/API 결과는 이 분석 파이프라인의 허가된 입력으로 취급하지 않습니다. "
            "별도로 허락받은 원 제공처의 RSS/HTML 소스를 사용하세요."
        )
    if not (
        source.rights_reference
        and source.rights_for_storage
        and source.rights_for_local_analysis
        and source.rights_for_ai
        and source.rights_for_public_display
        and source.publisher
        and source.allowed_domains
    ):
        raise RightsConfigurationError(
            f"{source.id}: rights_reference, rights_for_storage, "
            "rights_for_local_analysis, rights_for_ai, "
            "rights_for_public_display, publisher, allowed_domains를 확인하세요."
        )
    if source.fetch_body and not source.rights_for_full_text:
        raise RightsConfigurationError(
            f"{source.id}: 본문 수집에는 rights_for_full_text=true가 필요합니다."
        )
    if source.url:
        authorize_article_url(source, source.url)


def authorize_article_url(source: SourceConfig, url: str) -> None:
    # Licensed sources must declare allowed_domains in authorize_source.
    # Private research keeps the original collectors, some of which discover
    # destination publishers dynamically.
    if not source.allowed_domains:
        return
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host or not any(
        host == domain.lower().rstrip(".")
        or host.endswith("." + domain.lower().rstrip("."))
        for domain in source.allowed_domains
    ):
        raise RightsConfigurationError(
            f"{source.id}: 허가된 도메인 밖의 기사 URL은 저장하지 않습니다: {host or '(없음)'}"
        )
