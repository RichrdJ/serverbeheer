"""VMware vSphere (vCenter of losse ESXi-host): snapshot maken vóór het updaten."""
from __future__ import annotations

import re
import time

from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim

from .remote import RemoteError

PREFIX = "ServerBeheer"


def _connect(cfg: dict):
    kw = dict(host=cfg["host"], port=int(cfg.get("port") or 443), user=cfg["username"], pwd=cfg["password"],
              httpConnectionTimeout=20)
    if not cfg.get("verify"):
        kw["disableSslCertValidation"] = True
    try:
        return SmartConnect(**kw)
    except vim.fault.InvalidLogin:
        raise RemoteError("Inloggen bij VMware mislukt (controleer gebruikersnaam en wachtwoord)")
    except Exception as e:
        raise RemoteError(f"Geen verbinding met VMware op {cfg['host']}: {getattr(e, 'msg', None) or e}")


def _wait(task, timeout: int = 3600) -> None:
    deadline = time.time() + timeout
    while task.info.state in (vim.TaskInfo.State.queued, vim.TaskInfo.State.running):
        if time.time() > deadline:
            raise RemoteError("VMware-taak duurde te lang")
        time.sleep(2)
    if task.info.state != vim.TaskInfo.State.success:
        err = task.info.error
        raise RemoteError(f"VMware-taak mislukt: {getattr(err, 'msg', None) or err}")


def _all_vms(content) -> list:
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True)
    try:
        return list(view.view)
    finally:
        view.Destroy()


def _find_vm(content, s: dict, cache: dict | None = None):
    """Zoekt de VM bij server s. Met 'cache' wordt de VM-lijst maar één keer opgehaald."""
    want = (s.get("vm_name") or "").strip()
    if not want:
        # Automatisch: eerst op IP/DNS-naam (vereist VMware Tools), anders op servernaam.
        idx = content.searchIndex
        if re.fullmatch(r"[0-9.]+|[0-9A-Fa-f:]+", s["host"]):
            vm = idx.FindByIp(None, s["host"], True)
        else:
            vm = idx.FindByDnsName(None, s["host"], True)
        if vm:
            return vm
        want = s["name"].strip()
    cache = cache if cache is not None else {}
    if "vms" not in cache:
        cache["vms"] = [(v.name.lower(), v) for v in _all_vms(content)]
    matches = [v for name, v in cache["vms"] if name == want.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RemoteError(
            f"Geen VM gevonden in VMware voor '{want}'. Vul bij Bewerken de exacte VM-naam in, "
            "of zet de snapshot-optie voor deze server uit."
        )
    raise RemoteError(f"Meerdere VM's heten '{want}'; de naam moet uniek zijn om een snapshot te kunnen maken.")


def _own_snapshots(vm) -> list:
    found = []

    def walk(nodes):
        for n in nodes:
            if n.name.startswith(PREFIX):
                found.append(n)
            walk(n.childSnapshotList)

    if vm.snapshot:
        walk(vm.snapshot.rootSnapshotList)
    return found


def test(cfg: dict) -> str:
    si = _connect(cfg)
    try:
        content = si.RetrieveContent()
        return f"{content.about.fullName} — {len(_all_vms(content))} VM's zichtbaar"
    finally:
        Disconnect(si)


_NOT_APT = ("red hat", "rhel", "centos", "suse", "sles", "oracle", "rocky", "alma", "fedora", "photon",
            "amazon", "coreos")


def _os_type(guest_id: str, full_name: str):
    """'windows', 'ubuntu' (apt-gebaseerd) of None als het systeem niet ondersteund wordt."""
    low = f"{guest_id} {full_name}".lower()
    if guest_id.lower().startswith("win") or "windows" in low:
        return "windows"
    if "ubuntu" in low or "debian" in low:
        return "ubuntu"
    if "linux" in low and not any(k in low for k in _NOT_APT):
        return "ubuntu"  # "Other Linux": waarschijnlijk bruikbaar, de naam staat erbij in de lijst
    return None


def list_vms(cfg: dict) -> list:
    """Alle VM's (geen templates) met naam, IP-adres en besturingssysteem."""
    si = _connect(cfg)
    try:
        out = []
        for vm in _all_vms(si.RetrieveContent()):
            try:
                sm = vm.summary
            except Exception:
                continue  # VM is intussen verdwenen of niet leesbaar
            c, g = sm.config, sm.guest
            if c is None or c.template:
                continue
            full = (g.guestFullName if g and g.guestFullName else c.guestFullName) or ""
            out.append({
                "name": c.name,
                "ip": (g.ipAddress if g else None) or "",
                "hostname": (g.hostName if g else None) or "",
                "guest": full,
                "os": _os_type(c.guestId or "", full),
                "powered_on": str(sm.runtime.powerState) == "poweredOn",
            })
        return sorted(out, key=lambda v: v["name"].lower())
    except RemoteError:
        raise
    except Exception as e:
        raise RemoteError(f"VMware-fout: {getattr(e, 'msg', None) or e}")
    finally:
        Disconnect(si)


def list_own_snapshots(cfg: dict, servers: list) -> list:
    """Alle snapshots die ServerBeheer zelf heeft gemaakt, voor de opgegeven servers."""
    si = _connect(cfg)
    try:
        content, cache, out = si.RetrieveContent(), {}, []
        for s in servers:
            try:
                vm = _find_vm(content, s, cache)
            except RemoteError:
                continue  # geen (unieke) VM bij deze server
            for n in _own_snapshots(vm):
                out.append({
                    "server_id": s["id"], "server": s["name"], "vm": vm.name,
                    "id": n.snapshot._moId, "name": n.name, "created": n.createTime.timestamp(),
                })
        return sorted(out, key=lambda x: x["created"])
    except RemoteError:
        raise
    except Exception as e:
        raise RemoteError(f"VMware-fout: {getattr(e, 'msg', None) or e}")
    finally:
        Disconnect(si)


def _with_own_snapshot(cfg: dict, s: dict, snap_id: str, log, action) -> None:
    """Zoekt een eigen snapshot op id en voert 'action(vm, node)' uit. Nooit op andermans snapshots."""
    log(f"VMware: verbinden met {cfg['host']}…")
    si = _connect(cfg)
    try:
        vm = _find_vm(si.RetrieveContent(), s)
        node = next((n for n in _own_snapshots(vm) if n.snapshot._moId == snap_id), None)
        if node is None:
            raise RemoteError("Snapshot niet gevonden bij deze VM (mogelijk al verwijderd).")
        action(vm, node)
    except RemoteError:
        raise
    except Exception as e:
        raise RemoteError(f"VMware-fout: {getattr(e, 'msg', None) or e}")
    finally:
        Disconnect(si)


def remove_snapshot(cfg: dict, s: dict, snap_id: str, log) -> None:
    def action(vm, node):
        log(f"VMware: snapshot '{node.name}' van VM '{vm.name}' verwijderen…")
        _wait(node.snapshot.RemoveSnapshot_Task(removeChildren=False))
        log("VMware: snapshot verwijderd.")

    _with_own_snapshot(cfg, s, snap_id, log, action)


def revert_snapshot(cfg: dict, s: dict, snap_id: str, log) -> None:
    def action(vm, node):
        log(f"VMware: VM '{vm.name}' terugzetten naar snapshot '{node.name}'…")
        _wait(node.snapshot.RevertToSnapshot_Task())
        # Een snapshot zonder geheugen komt terug als uitgeschakelde VM.
        if str(vm.runtime.powerState) != "poweredOn":
            log("VMware: VM inschakelen…")
            _wait(vm.PowerOnVM_Task())
        log("VMware: teruggezet.\n")

    _with_own_snapshot(cfg, s, snap_id, log, action)


def snapshot(cfg: dict, s: dict, log) -> None:
    """Maakt een snapshot (zonder geheugen) van de VM die bij server s hoort."""
    log(f"VMware: verbinden met {cfg['host']}…")
    si = _connect(cfg)
    try:
        vm = _find_vm(si.RetrieveContent(), s)
        log(f"VMware: VM '{vm.name}' gevonden.")
        if cfg.get("cleanup", True):
            for old in _own_snapshots(vm):
                log(f"VMware: oude snapshot '{old.name}' verwijderen…")
                _wait(old.snapshot.RemoveSnapshot_Task(removeChildren=False))
        name = f"{PREFIX} vóór update {time.strftime('%Y-%m-%d %H:%M')}"
        log(f"VMware: snapshot '{name}' maken…")
        _wait(vm.CreateSnapshot_Task(
            name=name,
            description="Automatisch gemaakt door ServerBeheer vóór het installeren van updates.",
            memory=False, quiesce=False,
        ))
        log("VMware: snapshot gemaakt.\n")
    except RemoteError:
        raise
    except Exception as e:
        raise RemoteError(f"VMware-fout: {getattr(e, 'msg', None) or e}")
    finally:
        Disconnect(si)
