"""ServerBeheer — webinterface + API."""
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.sessions import SessionMiddleware

from . import remote, store, vmware

STATIC = Path(__file__).parent / "static"
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL_MINUTES", "60") or 0)
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
MIN_PASSWORD = 10

app = FastAPI(title="ServerBeheer", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    else:
        # Pagina's en scripts altijd opnieuw valideren, zodat de browser na een update geen oude versie toont.
        resp.headers["Cache-Control"] = "no-cache"
    return resp


app.add_middleware(
    SessionMiddleware, secret_key=store.SESSION_SECRET, session_cookie="serverbeheer",
    same_site="strict", https_only=COOKIE_SECURE, max_age=12 * 3600,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ------------------------------------------------------------------ inloggen

_fails: dict[str, list[float]] = {}


def require_login(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Niet ingelogd")


class Login(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: Login, request: Request):
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 300]
    if len(recent) >= 5:
        raise HTTPException(429, "Te veel mislukte pogingen. Probeer het over 5 minuten opnieuw.")
    username = body.username.strip()
    if not store.check_login(username, body.password):
        _fails[ip] = recent + [now]
        raise HTTPException(401, "Onjuiste gebruikersnaam of wachtwoord")
    _fails.pop(ip, None)
    request.session["user"] = username
    return {"ok": True}


class Setup(BaseModel):
    username: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(max_length=200)


@app.post("/api/setup")
def setup(body: Setup, request: Request):
    """Eerste keer: beheeraccount aanmaken. Werkt alleen zolang er nog geen account is."""
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(422, f"Kies een wachtwoord van minimaal {MIN_PASSWORD} tekens")
    if not store.create_first_user(body.username, body.password):
        raise HTTPException(409, "Er bestaat al een account. Log in.")
    request.session["user"] = body.username
    return {"ok": True}


class PasswordChange(BaseModel):
    current: str
    new: str = Field(max_length=200)


@app.post("/api/password", dependencies=[Depends(require_login)])
def change_password(body: PasswordChange, request: Request):
    user = request.session["user"]
    if not store.check_login(user, body.current):
        raise HTTPException(403, "Huidig wachtwoord is onjuist")
    if len(body.new) < MIN_PASSWORD:
        raise HTTPException(422, f"Kies een wachtwoord van minimaal {MIN_PASSWORD} tekens")
    store.set_password(user, body.new)
    return {"ok": True}


@app.get("/api/me", dependencies=[Depends(require_login)])
def me(request: Request):
    return {"username": request.session["user"]}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/")
def index(request: Request):
    if not store.has_user():
        return RedirectResponse("/setup")
    if not request.session.get("user"):
        return RedirectResponse("/login")
    return FileResponse(STATIC / "index.html")


@app.get("/login")
def login_page():
    if not store.has_user():
        return RedirectResponse("/setup")
    return FileResponse(STATIC / "login.html")


@app.get("/setup")
def setup_page():
    if store.has_user():
        return RedirectResponse("/login")
    return FileResponse(STATIC / "setup.html")


@app.get("/healthz")
def healthz():
    return {"ok": True}


# --------------------------------------------------------------------- taken

_busy: dict[int, int] = {}  # server_id -> job_id
_busy_lock = threading.Lock()
_slots = threading.Semaphore(8)


def _do_check(sid: int, log) -> None:
    s = store.server(sid)
    try:
        st = remote.check(s, log)
    except Exception as e:
        old = s["status"]
        store.set_status(sid, {**old, "online": False, "error": str(e), "checked_at": time.time()})
        raise
    st["checked_at"] = time.time()
    store.set_status(sid, st)
    n = len(st["updates"])
    log(f"{n} update(s) beschikbaar" + (", herstart nodig" if st["reboot_required"] else "") + ".")


def _run_job(job_id: int, sid: int, kind: str, arg: Optional[str] = None) -> None:
    def log(msg: str, nl: bool = True) -> None:
        if nl and not msg.endswith("\n"):
            msg += "\n"
        store.x("UPDATE jobs SET log = log || ? WHERE id=?", (msg, job_id))

    status = "ok"
    with _slots:
        try:
            s = store.server(sid)
            if kind == "check":
                _do_check(sid, log)
            elif kind in ("update", "update_reboot"):
                cfg = store.get_vmware()
                if cfg and s["snapshot"]:
                    # Mislukt de snapshot, dan wordt er niet geüpdatet.
                    vmware.snapshot(cfg, s, log)
                remote.update(s, log)
                store.x("UPDATE servers SET last_update=? WHERE id=?", (time.time(), sid))
                if kind == "update_reboot":
                    # Alleen bereikt als het updaten gelukt is; bij een fout wordt niet herstart.
                    log("\nUpdates geïnstalleerd. Server herstarten…")
                    remote.reboot(s, log)
                    remote.wait_online(s, log)
                else:
                    log("\nUpdates geïnstalleerd. Status opnieuw controleren…")
                _do_check(sid, log)
            elif kind == "reboot":
                remote.reboot(s, log)
                remote.wait_online(s, log)
                _do_check(sid, log)
            elif kind in ("snap_delete", "snap_revert"):
                cfg = store.get_vmware()
                if not cfg:
                    raise remote.RemoteError("De VMware-koppeling is niet ingesteld")
                if kind == "snap_delete":
                    vmware.remove_snapshot(cfg, s, arg, log)
                else:
                    vmware.revert_snapshot(cfg, s, arg, log)
                    remote.wait_online(s, log)
                    _do_check(sid, log)
        except Exception as e:
            status = "failed"
            log(f"\nFOUT: {e}")
        finally:
            store.x("UPDATE jobs SET status=?, finished=? WHERE id=?", (status, time.time(), job_id))
            with _busy_lock:
                _busy.pop(sid, None)


def start_job(sid: int, kind: str, arg: Optional[str] = None) -> Optional[int]:
    row = store.q("SELECT username FROM servers WHERE id=?", (sid,))
    if not row or not row[0]["username"]:
        return None  # geïmporteerde server waarvoor nog geen login is ingesteld
    with _busy_lock:
        if sid in _busy:
            return None
        job_id = store.x(
            "INSERT INTO jobs (server_id, kind, status, started) VALUES (?,?,?,?)",
            (sid, kind, "running", time.time()),
        )
        _busy[sid] = job_id
    # Logs bewaren: de laatste 20 controles en apart de laatste 50 overige taken,
    # zodat update-logs niet door de uurlijkse controles worden verdrongen.
    for cond, keep in (("kind='check'", 20), ("kind!='check'", 50)):
        store.x(
            f"DELETE FROM jobs WHERE server_id=? AND {cond} AND id NOT IN "
            f"(SELECT id FROM jobs WHERE server_id=? AND {cond} ORDER BY id DESC LIMIT {keep})",
            (sid, sid),
        )
    threading.Thread(target=_run_job, args=(job_id, sid, kind, arg), daemon=True).start()
    return job_id


def _snapshot_cleaner() -> None:
    """Verwijdert elk uur eigen snapshots die ouder zijn dan de ingestelde bewaartermijn."""
    time.sleep(300)
    while True:
        try:
            cfg = store.get_vmware()
            days = int((cfg or {}).get("retention_days") or 0)
            if cfg and days > 0:
                servers = store.q("SELECT id, name, host, vm_name FROM servers")
                for sn in vmware.list_own_snapshots(cfg, servers):
                    if time.time() - sn["created"] > days * 86400:
                        start_job(sn["server_id"], "snap_delete", sn["id"])
        except Exception as e:
            print(f"Snapshot-opruiming mislukt: {e}", flush=True)
        time.sleep(3600)


def _scheduler() -> None:
    time.sleep(20)
    while True:
        for row in store.q("SELECT id FROM servers"):
            start_job(row["id"], "check")
        time.sleep(CHECK_INTERVAL * 60)


@app.on_event("startup")
def startup() -> None:
    store.x(
        "UPDATE jobs SET status='failed', finished=?, log = log || ? WHERE status='running'",
        (time.time(), "\nAfgebroken: de beheercontainer is herstart.\n"),
    )
    if CHECK_INTERVAL > 0:
        threading.Thread(target=_scheduler, daemon=True).start()
    threading.Thread(target=_snapshot_cleaner, daemon=True).start()


# ------------------------------------------------------------------ servers

HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._:-]{0,251}[A-Za-z0-9])?$")


class ServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    host: str
    os: Literal["ubuntu", "windows"]
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=120)
    auth: Literal["password", "key"] = "password"
    password: str = ""
    private_key: str = ""
    winrm_ssl: bool = False
    winrm_verify: bool = False
    snapshot: bool = True
    vm_name: str = Field(default="", max_length=120)

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        v = v.strip()
        if not HOST_RE.match(v):
            raise ValueError("Ongeldige hostnaam of IP-adres")
        return v


# ------------------------------------------------------------------- VMware

class VMwareIn(BaseModel):
    host: str
    port: int = Field(default=443, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=200)
    password: str = ""
    verify: bool = False
    cleanup: bool = True
    retention_days: int = Field(default=0, ge=0, le=365)  # 0 = nooit automatisch verwijderen

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        v = v.strip()
        if not HOST_RE.match(v):
            raise ValueError("Ongeldige hostnaam of IP-adres")
        return v


def _vmware_cfg(body: VMwareIn) -> dict:
    cur = store.get_vmware() or {}
    password = body.password or cur.get("password", "")  # leeg = bestaand wachtwoord behouden
    if not password:
        raise HTTPException(422, "Wachtwoord is verplicht")
    return {**body.model_dump(), "username": body.username.strip(), "password": password}


@app.get("/api/vmware", dependencies=[Depends(require_login)])
def vmware_get():
    cfg = store.get_vmware()
    if not cfg:
        return {"configured": False}
    return {"configured": True, **{k: v for k, v in cfg.items() if k != "password"}}


@app.put("/api/vmware", dependencies=[Depends(require_login)])
def vmware_put(body: VMwareIn):
    store.set_vmware(_vmware_cfg(body))
    return {"ok": True}


@app.delete("/api/vmware", dependencies=[Depends(require_login)])
def vmware_delete():
    store.set_vmware(None)
    return {"ok": True}


@app.post("/api/vmware/test", dependencies=[Depends(require_login)])
def vmware_test(body: VMwareIn):
    try:
        return {"ok": True, "info": vmware.test(_vmware_cfg(body))}
    except remote.RemoteError as e:
        raise HTTPException(502, str(e))


def _is_linked(vm: dict, servers: list) -> bool:
    n = vm["name"].lower()
    return any(
        (s["vm_name"] or "").lower() == n or s["name"].lower() == n or (vm["ip"] and s["host"] == vm["ip"])
        for s in servers
    )


def _vmware_vms() -> list:
    cfg = store.get_vmware()
    if not cfg:
        raise HTTPException(409, "Stel eerst de VMware-koppeling in")
    try:
        return vmware.list_vms(cfg)
    except remote.RemoteError as e:
        raise HTTPException(502, str(e))


@app.get("/api/vmware/vms", dependencies=[Depends(require_login)])
def vmware_vms():
    servers = store.q("SELECT name, host, vm_name FROM servers")
    return [{**vm, "linked": _is_linked(vm, servers)} for vm in _vmware_vms()]


@app.get("/api/vmware/snapshots", dependencies=[Depends(require_login)])
def vmware_snapshots():
    cfg = store.get_vmware()
    if not cfg:
        raise HTTPException(409, "Stel eerst de VMware-koppeling in")
    try:
        return vmware.list_own_snapshots(cfg, store.q("SELECT id, name, host, vm_name FROM servers"))
    except remote.RemoteError as e:
        raise HTTPException(502, str(e))


@app.post("/api/servers/{sid}/snapshots/{snap_id}/{what}", dependencies=[Depends(require_login)])
def snapshot_action(sid: int, snap_id: str, what: Literal["revert", "delete"]):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", snap_id):
        raise HTTPException(422, "Ongeldige snapshot")
    s = store.server(sid)
    if not s:
        raise HTTPException(404, "Server niet gevonden")
    if not s["username"]:
        raise HTTPException(409, "Stel eerst de login voor deze server in via Bewerken")
    job_id = start_job(sid, "snap_revert" if what == "revert" else "snap_delete", snap_id)
    if job_id is None:
        raise HTTPException(409, "Er loopt al een taak op deze server")
    return {"job_id": job_id}


class ImportIn(BaseModel):
    names: list[str] = Field(max_length=1000)
    linux_user: str = Field(default="", max_length=120)
    linux_password: str = ""
    windows_user: str = Field(default="", max_length=120)
    windows_password: str = ""


@app.post("/api/vmware/import", dependencies=[Depends(require_login)])
def vmware_import(body: ImportIn):
    """Voegt de gekozen VM's toe als server. Zonder login krijgen ze de status 'login nodig'."""
    wanted = {n.lower() for n in body.names}
    servers = store.q("SELECT name, host, vm_name FROM servers")
    added, skipped = 0, []
    for vm in _vmware_vms():
        if vm["name"].lower() not in wanted:
            continue
        wanted.discard(vm["name"].lower())
        if _is_linked(vm, servers):
            skipped.append(f"{vm['name']}: al gekoppeld")
            continue
        if not vm["os"]:
            skipped.append(f"{vm['name']}: besturingssysteem niet ondersteund")
            continue
        host = vm["ip"] or vm["hostname"] or vm["name"]
        if not HOST_RE.match(host):
            skipped.append(f"{vm['name']}: geen IP-adres bekend (VMware Tools actief?)")
            continue
        win = vm["os"] == "windows"
        user = (body.windows_user if win else body.linux_user).strip()
        password = body.windows_password if win else body.linux_password
        if not (user and password):
            user, password = "", ""
        sid = store.x(
            "INSERT INTO servers (name, host, port, os, username, auth, password, snapshot, vm_name) "
            "VALUES (?,?,?,?,?,'password',?,1,?)",
            (vm["name"][:80], host, 5985 if win else 22, vm["os"], user, store.enc(password), vm["name"]),
        )
        servers.append({"name": vm["name"], "host": host, "vm_name": vm["name"]})
        added += 1
        if user:
            start_job(sid, "check")
    return {"added": added, "skipped": skipped}


def _public(s: dict) -> dict:
    last = store.q("SELECT id, kind, status FROM jobs WHERE server_id=? ORDER BY id DESC LIMIT 1", (s["id"],))
    return {
        "id": s["id"], "name": s["name"], "host": s["host"], "port": s["port"], "os": s["os"],
        "username": s["username"], "auth": s["auth"],
        "winrm_ssl": bool(s["winrm_ssl"]), "winrm_verify": bool(s["winrm_verify"]),
        "has_hostkey": bool(s["hostkey"]),
        "snapshot": bool(s["snapshot"]), "vm_name": s["vm_name"],
        "needs_login": not s["username"],
        "last_update": s["last_update"],
        "status": json.loads(s["status"] or "{}"),
        "last_job": last[0] if last else None,
    }


@app.get("/api/servers", dependencies=[Depends(require_login)])
def list_servers():
    return [_public(s) for s in store.q("SELECT * FROM servers ORDER BY name COLLATE NOCASE")]


def _default_port(body: ServerIn) -> int:
    if body.port:
        return body.port
    if body.os == "ubuntu":
        return 22
    return 5986 if body.winrm_ssl else 5985


@app.post("/api/servers", dependencies=[Depends(require_login)])
def add_server(body: ServerIn):
    auth = "password" if body.os == "windows" else body.auth
    if auth == "password" and not body.password:
        raise HTTPException(422, "Wachtwoord is verplicht")
    if auth == "key" and not body.private_key.strip():
        raise HTTPException(422, "Private key is verplicht")
    sid = store.x(
        "INSERT INTO servers (name, host, port, os, username, auth, password, private_key, winrm_ssl, winrm_verify, "
        "snapshot, vm_name) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (body.name.strip(), body.host, _default_port(body), body.os, body.username.strip(), auth,
         store.enc(body.password), store.enc(body.private_key.strip() + "\n" if body.private_key.strip() else ""),
         int(body.winrm_ssl), int(body.winrm_verify), int(body.snapshot), body.vm_name.strip()),
    )
    start_job(sid, "check")
    return {"id": sid}


@app.put("/api/servers/{sid}", dependencies=[Depends(require_login)])
def edit_server(sid: int, body: ServerIn):
    cur = store.server(sid)
    if not cur:
        raise HTTPException(404, "Server niet gevonden")
    auth = "password" if body.os == "windows" else body.auth
    # Lege geheimen betekenen: bestaande waarde behouden.
    password = body.password or cur["password"]
    key = (body.private_key.strip() + "\n") if body.private_key.strip() else cur["private_key"]
    if auth == "password" and not password:
        raise HTTPException(422, "Wachtwoord is verplicht")
    if auth == "key" and not key:
        raise HTTPException(422, "Private key is verplicht")
    hostkey = cur["hostkey"] if (body.host == cur["host"] and body.os == cur["os"]) else ""
    store.x(
        "UPDATE servers SET name=?, host=?, port=?, os=?, username=?, auth=?, password=?, private_key=?, "
        "winrm_ssl=?, winrm_verify=?, hostkey=?, snapshot=?, vm_name=? WHERE id=?",
        (body.name.strip(), body.host, _default_port(body), body.os, body.username.strip(), auth,
         store.enc(password), store.enc(key), int(body.winrm_ssl), int(body.winrm_verify), hostkey,
         int(body.snapshot), body.vm_name.strip(), sid),
    )
    start_job(sid, "check")
    return {"ok": True}


@app.delete("/api/servers/{sid}", dependencies=[Depends(require_login)])
def delete_server(sid: int):
    if sid in _busy:
        raise HTTPException(409, "Er loopt nog een taak op deze server")
    store.x("DELETE FROM jobs WHERE server_id=?", (sid,))
    store.x("DELETE FROM servers WHERE id=?", (sid,))
    return {"ok": True}


@app.post("/api/servers/{sid}/reset-hostkey", dependencies=[Depends(require_login)])
def reset_hostkey(sid: int):
    store.x("UPDATE servers SET hostkey='' WHERE id=?", (sid,))
    return {"ok": True}


@app.post("/api/servers/{sid}/{kind}", dependencies=[Depends(require_login)])
def action(sid: int, kind: Literal["check", "update", "update_reboot", "reboot"]):
    s = store.server(sid)
    if not s:
        raise HTTPException(404, "Server niet gevonden")
    if not s["username"]:
        raise HTTPException(409, "Stel eerst de login voor deze server in via Bewerken")
    job_id = start_job(sid, kind)
    if job_id is None:
        raise HTTPException(409, "Er loopt al een taak op deze server")
    return {"job_id": job_id}


@app.post("/api/check-all", dependencies=[Depends(require_login)])
def check_all():
    started = sum(1 for r in store.q("SELECT id FROM servers") if start_job(r["id"], "check"))
    return {"started": started}


@app.get("/api/jobs/{job_id}", dependencies=[Depends(require_login)])
def get_job(job_id: int):
    rows = store.q("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not rows:
        raise HTTPException(404, "Taak niet gevonden")
    return rows[0]


@app.get("/api/servers/{sid}/jobs", dependencies=[Depends(require_login)])
def server_jobs(sid: int):
    return store.q(
        "SELECT id, kind, status, started, finished FROM jobs WHERE server_id=? ORDER BY id DESC LIMIT 70", (sid,)
    )
