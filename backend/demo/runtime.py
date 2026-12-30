"""Mount a closed, offline walkthrough only inside a dedicated lab process."""
import os
from contextlib import contextmanager
from pathlib import Path
import secrets
import sys

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from backend.demo.adapter import ASSETS
from backend.demo.fixtures import seed
from backend.platform.settings import ROOT, database_options, demo_enabled


class DemoEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry: str


@contextmanager
def isolate_network(db_port):
    # The demo has a dedicated process. Do not let optional integrations call a real service.
    active = True

    def offline(event, args):
        if not active:
            return
        if event == "socket.getaddrinfo" and args[0] not in (None, "127.0.0.1", "::1", "localhost"):
            raise PermissionError("演示禁止外部域名解析。")
        if event == "socket.connect":
            target = args[1]
            if isinstance(target, tuple) and target[:2] == ("127.0.0.1", db_port):
                return
            # Windows uses a loopback socket pair for the asyncio event loop.
            f = sys._getframe(1)
            while f:
                if "socketpair" in f.f_code.co_name and isinstance(target, tuple) and target[0] in ("::1", "127.0.0.1"):
                    return
                f = f.f_back
            raise PermissionError("演示不允许连接其他服务。")
        if event in ("subprocess.Popen", "os.system", "os.startfile"):
            raise PermissionError("演示禁用外部命令和摄像头抓拍。")
    sys.addaudithook(offline)
    try:
        yield
    finally:
        # Audit hooks are process-wide. Disarm before the parent tears down this lab's container.
        active = False


def build_demo(root: Path, port: int):
    if not demo_enabled() or root.resolve() != Path(os.environ["SAFETY_DEMO_ROOT"]).resolve():
        raise RuntimeError("请通过 python -m tools.lab demo 启动。")
    db = database_options()
    if db["port"] == 3306 or port == 8000:
        raise RuntimeError("演示必须使用独立端口。")
    from backend.api.ai import task_queue, UPLOAD_DIR
    from backend.equipment.equipment_media import MEDIA_ROOT
    from backend.platform.workflow_access import transaction, digest
    from main import app
    if UPLOAD_DIR.resolve().parent != root.resolve() or MEDIA_ROOT != root.resolve():
        raise RuntimeError("演示媒体与上传目录必须完全隔离。")
    if getattr(app.state, "walkthrough", False):
        raise RuntimeError("演示已初始化。")
    roles, task_id, document_id = seed(root, port)
    app.state.walkthrough = True
    router = APIRouter(prefix="/demo", include_in_schema=False)
    with transaction(task_queue) as cur:
        cur.execute("SELECT id FROM task_detail WHERE task_id=%s AND equipment_id='A-05'", (task_id,))
        first = cur.fetchone()["id"]
    targets = {
        "vision": ("inspector", f"task/{task_id}/{first}/0/0"),
        "knowledge": ("knowledge", "knowledge"),
        "digital": ("inspector", "digital"),
        "overview": ("inspector", "overview-screen"),
        "lead": ("lead", "lists"),
        "safety": ("safety", "orders"),
        "manager": ("manager", "progress"),
        "review": ("lead", "reviews"),
    }
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    web = ROOT / "web"
    template = (web / "account.html").read_text("utf-8")
    start = template.index('    <script type="module"')
    end = template.index("</script>", start) + len("</script>")
    home = template[:start] + (
        '    <link rel="stylesheet" href="/demo/style.css" />\n'
        '    <script type="module" src="/demo/entry.js"></script>'
    ) + template[end:]
    home = home.replace("<h1 id=\"account-title\">登录", '<h1 id="account-title">本地演示')
    page_headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"}

    @app.middleware("http")
    async def local_walkthrough(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in hosts or not request.client or request.client.host not in {"127.0.0.1", "::1"}:
            return JSONResponse({"detail": "仅允许本机演示。"}, status_code=403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin and origin != "http://" + host:
                return JSONResponse({"detail": "请在本机演示页面操作。"}, status_code=403)
        path = request.url.path
        if path in {"/", "/login", "/register"}:
            return HTMLResponse(home, headers=page_headers)
        if path == "/workbench":
            html = (web / "index.html").read_text("utf-8")
            html = html.replace("<body>", '<body data-demo="1">').replace(
                "</head>", '<link rel="stylesheet" href="/demo/style.css" /></head>')
            return HTMLResponse(html, headers=page_headers)
        if request.method not in ("GET", "HEAD") and (
                (path.startswith(("/auth/", "/users", "/organizations", "/notifications/sms", "/operations/",
                                  "/projects", "/ai/models", "/ai/knowledge", "/inspection/schedules",
                                  "/inspection/tasks/delete", "/rectification-flows/delete"))
                 and path not in {"/auth/logout", "/ai/knowledge/search"})):
            return JSONResponse({"detail": "演示已关闭账号、资料与外部服务配置。"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.get("/entry.js")
    def entry_js():
        return FileResponse(web / "demo.js", media_type="text/javascript")

    @router.get("/style.css")
    def entry_css():
        return FileResponse(web / "demo.css", media_type="text/css")

    @router.get("/sample/{kind}")
    def picture(kind: str):
        names = {"before": "edge-before.png", "after": "edge-after.png", "opening": "opening.png",
                 "cover": "opening-after.png"}
        if kind not in names:
            raise HTTPException(404)
        return FileResponse(ASSETS / names[kind], media_type="image/png")

    @router.get("/source", response_class=PlainTextResponse)
    def source():
        with transaction(task_queue) as cur:
            cur.execute("SELECT title,source_text FROM knowledge_document WHERE id=%s", (document_id,))
            doc = cur.fetchone()
        if not doc:
            raise HTTPException(404)
        return doc["title"] + "\n自编演示材料，不能作为法规依据。\n\n" + doc["source_text"]

    @router.get("/catalog")
    def catalog():
        with transaction(task_queue) as cur:
            cur.execute("SELECT p.project_name,t.hazard_count FROM task t JOIN inspection_task it "
                        "ON t.task_id=it.task_id JOIN project p ON p.project_id=it.project_id "
                        "WHERE t.task_id=%s AND t.deleted_at IS NULL", (task_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(409, "演示批次已删除，重新启动本地演示即可恢复。")
            cur.execute("SELECT title,article,original_text FROM knowledge_clause c JOIN knowledge_document d "
                        "ON d.id=c.document_id WHERE d.id=%s ORDER BY c.id LIMIT 1", (document_id,))
            clause = cur.fetchone()
        return {"project": row["project_name"] or "项目名称未登记", "count": row["hazard_count"], "clause": clause}

    @router.post("/session")
    def session(body: DemoEntry, request: Request, response: Response):
        if request.headers.get("x-safety-demo") != "local" or body.entry not in targets:
            raise HTTPException(403, "请选择有效的演示入口。")
        role, destination = targets[body.entry]
        token = secrets.token_urlsafe(32)
        with transaction(task_queue) as cur:
            cur.execute("UPDATE workflow_user SET session_hash=%s,session_expires=NOW()+INTERVAL 2 HOUR,"
                        "login_date=CURDATE() WHERE id=%s AND enabled=1 AND username=%s",
                        (digest(token), roles[role], "sample_" + role))
            if cur.rowcount != 1:
                raise HTTPException(409, "当前角色不可用，请重启本地演示。")
        response.headers["Cache-Control"] = "no-store"
        return {"access_token": token, "destination": destination}

    app.include_router(router)
    return app
