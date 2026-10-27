"""Read-only Manager/Agent/Batch progress monitor."""
import json
from cloud_error_details import show_errors
import re
import sqlite3
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
load_dotenv(".env.worker", override=True)

from openai import OpenAI
from sqlalchemy import create_engine, select, text
from progcons.config import Settings
from progcons.category_agents import ManagerCycle, CategoryAgentRun, AnalysisJob

settings = Settings()
zone = ZoneInfo("Asia/Seoul")
engine = create_engine(settings.database_url)
client = OpenAI(api_key=settings.openai_api_key, timeout=10, max_retries=0)

categories = {
    "politics": "정치", "society": "사회", "economy": "경제",
    "international": "국제", "culture": "문화",
    "sports": "스포츠", "tech_science": "IT·과학",
}
labels = {
    "queued": "제출대기", "submitted": "응답대기",
    "completed": "완료", "failed": "실패",
    "waiting_batch": "Batch대기", "running": "실행중",
    "building": "구성중", "ready": "준비완료",
    "published": "게시완료", "excluded": "제외",
    "completed_with_errors": "종료·오류기록",
}
def label(value):
    return labels.get(str(value), str(value))

def stage(request):
    raw = request.get("options")
    if isinstance(raw, dict):
        options = raw
    elif isinstance(raw, (str, bytes, bytearray)):
        try:
            options = json.loads(raw)
        except (ValueError, TypeError):
            options = {}
    else:
        options = {}

    if not isinstance(options, dict):
        options = {}

    text_options = options.get("text")
    if not isinstance(text_options, dict):
        text_options = {}

    format_options = text_options.get("format")
    if not isinstance(format_options, dict):
        format_options = {}

    name = format_options.get("name")
    if not isinstance(name, str) or not name.strip():
        return "단계정보없음"

    return "기사분석" if name == "ArticleAnalysisOutput" else name


def stamp(value):
    if value is None:
        return "-"
    try:
        return datetime.fromtimestamp(float(value), zone).strftime("%H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        if isinstance(value, datetime):
            return value.astimezone(zone).strftime("%H:%M:%S")
        return str(value)[:19]

M = ManagerCycle.__table__
A = CategoryAgentRun.__table__
J = AnalysisJob.__table__
T = AnalysisJob.metadata.tables.get("topics")

def application_snapshot():
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        cycle = conn.execute(
            select(M).order_by(M.c.id.desc()).limit(1)
        ).mappings().first()
        agents = []
        if cycle:
            agents = list(conn.execute(
                select(A).where(A.c.cycle_id == cycle["id"])
            ).mappings())

        query = select(J)
        if T is not None and "category" in T.c:
            query = select(
                J, T.c.category.label("dashboard_category")
            ).outerjoin(T, J.c.topic_id == T.c.id)
        order = J.c.id if "id" in J.c else next(iter(J.primary_key.columns))
        jobs = list(conn.execute(
            query.order_by(order.desc()).limit(100)
        ).mappings())
        return cycle, agents, jobs

def batch_snapshot():
    path = Path(settings.llm_state_file).resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3) as conn:
        conn.row_factory = sqlite3.Row
        requests = {
            row["key"]: dict(row)
            for row in conn.execute(
                "SELECT key,status,options,group_id,updated,error FROM llm_requests"
            )
        }
        batches = [
            dict(row) for row in conn.execute(
                "SELECT id,status,batch_id,updated,error FROM llm_batches ORDER BY updated"
            )
        ]
    return requests, batches

previous = {}
alerts = []
try:
    while True:
        print("\033[2J\033[H", end="")
        print(datetime.now(zone).strftime("%Y-%m-%d %H:%M:%S KST"))
        print("Manager / Agent / Batch 통합 진행 | 30초 갱신 | Ctrl+C 종료\n")
        try:
            cycle, agents, jobs = application_snapshot()
            requests, batches = batch_snapshot()

            if cycle:
                print(
                    f"Manager #{cycle['id']}: {label(cycle['status'])}"
                    f" | 단계={cycle.get('phase', '-')}"
                )

            print("\n[Batch 원격 처리]")
            for item in batches:
                if not item["batch_id"]:
                    continue
                try:
                    batch = client.batches.retrieve(item["batch_id"])
                    counts = batch.request_counts
                    age = max(0, int(time.time() - batch.created_at))
                    print(
                        f"{item['batch_id'][-12:]} | 원격={batch.status}"
                        f" | 앱={item['status']} | 경과={age // 60}분"
                    )
                    if counts:
                        print(
                            f"  전체 {counts.total}"
                            f" / 성공 {counts.completed} / 실패 {counts.failed}"
                        )
                    old = previous.get(batch.id)
                    if batch.status != old and batch.status in {
                        "completed", "failed", "expired", "cancelled"
                    }:
                        alerts.append(f"Batch {batch.id[-12:]} → {batch.status}")
                        print("\a", end="", flush=True)
                    previous[batch.id] = batch.status
                except Exception as exc:
                    print("  원격 조회 오류:", type(exc).__name__)

            print("\n[LLM 단계별 앱 반영 현황 — 저장된 전체 요청]")
            grouped = defaultdict(Counter)
            for request in requests.values():
                grouped[stage(request)][label(request["status"])] += 1
            for name, counts in grouped.items():
                print(name + ": " + " / ".join(
                    f"{status} {count}" for status, count in counts.items()
                ))

            agent_map = {str(a["category"]): a for a in agents}
            topic_jobs = defaultdict(list)
            seen = set()
            for job in jobs:
                topic_id = job.get("topic_id")
                if topic_id in seen:
                    continue
                seen.add(topic_id)
                category = job.get("dashboard_category")
                if category is None:
                    worker = str(job.get("worker_id") or "").split(":")
                    category = worker[-1] if worker else None
                topic_jobs[str(category)].append(job)

            print("\n[분야별 Agent / 최근 토픽 작업]")
            for category, name in categories.items():
                agent = agent_map.get(category)
                if agent:
                    print(
                        f"{name}: Agent={label(agent['status'])}"
                        f" / 단계={agent.get('phase', '-')}"
                        f" / 변경={stamp(agent.get('updated_at'))}"
                    )
                else:
                    print(f"{name}: Agent 기록 없음")
                for job in topic_jobs[category][:2]:
                    detail = label(job["status"])
                    if str(job["status"]) == "waiting_batch":
                        match = None
                        for value in job.values():
                            if isinstance(value, str):
                                match = re.search(r"batch_pending:([0-9a-f]{64})", value)
                                if match:
                                    break
                        request = requests.get(match.group(1)) if match else None
                        if request:
                            detail = (
                                f"{stage(request)} → {label(request['status'])}"
                                f" / 변경={stamp(request['updated'])}"
                            )
                        else:
                            detail += " / 연결된 요청 정보 없음"
                    print(f"  토픽 {job['topic_id']}: {detail}")

            show_errors(settings, cycle, agents, jobs, requests, batches)

            result = subprocess.check_output(
                ["systemctl", "show", "progcons-cloud-batch.service",
                 "-p", "ActiveState", "-p", "Result", "-p", "ExecMainStatus"],
                text=True, timeout=5,
            ).strip().replace("\n", " / ")
            print("\n[회수 작업] " + result)

            for message in alerts[-2:]:
                print("알림:", message)
        except Exception as exc:
            print("\n모니터 조회 오류:", type(exc).__name__)
            import traceback
            for frame in traceback.extract_tb(exc.__traceback__)[-4:]:
                print(
                    f"오류 위치: {Path(frame.filename).name}:"
                    f"{frame.lineno} ({frame.name})"
                )

        print("\n원격 완료 건수와 앱 반영 건수는 회수 시점에 따라 다를 수 있습니다.",
              flush=True)
        time.sleep(30)
except KeyboardInterrupt:
    print("\n모니터 종료. 분석·회수 서비스는 계속 실행됩니다.")
finally:
    client.close()
    engine.dispose()
