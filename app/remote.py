"""Acties op de beheerde servers: SSH (Ubuntu) en WinRM/PowerShell (Windows)."""
import codecs
import io
import json
import shlex
import socket
import time

import paramiko
from pypsrp.client import Client

from . import store


class RemoteError(Exception):
    pass


# ---------------------------------------------------------------- SSH / Ubuntu

def _pkey(text: str):
    last = None
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key(io.StringIO(text))
        except paramiko.PasswordRequiredException:
            raise RemoteError("De private key heeft een wachtwoordzin; gebruik een key zonder wachtwoordzin")
        except Exception as e:  # verkeerd sleuteltype: volgende proberen
            last = e
    raise RemoteError(f"Private key kon niet gelezen worden ({last})")


def ssh_connect(s: dict) -> paramiko.Transport:
    try:
        sock = socket.create_connection((s["host"], s["port"]), timeout=15)
    except OSError as e:
        raise RemoteError(f"Geen verbinding met {s['host']}:{s['port']} ({e})")
    t = paramiko.Transport(sock)
    try:
        t.start_client(timeout=20)
        k = t.get_remote_server_key()
        fp = f"{k.get_name()} {k.get_base64()}"
        # Host key wordt bij de eerste verbinding vastgelegd en daarna gecontroleerd,
        # vóórdat er inloggegevens naar de server gaan.
        if s.get("hostkey") and s["hostkey"] != fp:
            raise RemoteError(
                "De SSH host key van deze server is gewijzigd. Als dat klopt (bijv. herinstallatie), "
                "reset de host key via 'Bewerken'."
            )
        if not s.get("hostkey"):
            store.x("UPDATE servers SET hostkey=? WHERE id=?", (fp, s["id"]))
            s["hostkey"] = fp
        if s["auth"] == "key":
            t.auth_publickey(s["username"], _pkey(s["private_key"]))
        else:
            t.auth_password(s["username"], s["password"])
        t.set_keepalive(30)
        return t
    except paramiko.AuthenticationException:
        t.close()
        raise RemoteError("Inloggen mislukt (controleer gebruikersnaam en wachtwoord/key)")
    except RemoteError:
        t.close()
        raise
    except Exception as e:
        t.close()
        raise RemoteError(f"SSH-fout: {e}")


def ssh_run(t, s, cmd, sudo=False, on_output=None, idle_timeout=1800):
    """Voert één commando uit. Geeft (exitcode, uitvoer) terug."""
    feed_password = False
    if sudo and s["username"] != "root":
        if s["password"]:
            cmd = "sudo -S -p '' " + cmd
            feed_password = True
        else:
            cmd = "sudo -n " + cmd
    ch = t.open_session(timeout=20)
    ch.set_combine_stderr(True)
    ch.settimeout(idle_timeout)
    ch.exec_command(cmd)
    if feed_password:
        ch.sendall(s["password"] + "\n")
    ch.shutdown_write()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    out = []
    try:
        while True:
            data = ch.recv(4096)
            if not data:
                break
            text = decoder.decode(data)
            out.append(text)
            if on_output and text:
                on_output(text)
    except socket.timeout:
        ch.close()
        raise RemoteError("Commando gaf te lang geen uitvoer en is afgebroken")
    rc = ch.recv_exit_status()
    ch.close()
    return rc, "".join(out)


_LINUX_INFO = r"""
echo "##OS"; ( . /etc/os-release 2>/dev/null; echo "$PRETTY_NAME" )
echo "##UP"; cut -d. -f1 /proc/uptime
echo "##REBOOT"; if [ -f /var/run/reboot-required ]; then echo yes; else echo no; fi
echo "##PKGS"; LANG=C apt list --upgradable 2>/dev/null
"""

_APT_UPGRADE = (
    "env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get -y "
    "-o DPkg::Lock::Timeout=300 -o Dpkg::Options::=--force-confdef "
    "-o Dpkg::Options::=--force-confold upgrade --with-new-pkgs"
)


def _linux_check(s, log):
    t = ssh_connect(s)
    try:
        log("Pakketlijsten verversen (apt-get update)…")
        rc, out = ssh_run(t, s, "apt-get update -qq -o DPkg::Lock::Timeout=120", sudo=True, idle_timeout=600)
        if rc != 0:
            hint = " — heeft de gebruiker sudo-rechten?" if "sudo" in out or "password" in out else ""
            raise RemoteError(f"apt-get update mislukt (exit {rc}){hint}\n{out.strip()}")
        rc, out = ssh_run(t, s, "sh -c " + shlex.quote(_LINUX_INFO), idle_timeout=120)
    finally:
        t.close()
    sections, cur = {}, None
    for line in out.splitlines():
        if line.startswith("##"):
            cur = line[2:]
            sections[cur] = []
        elif cur:
            sections[cur].append(line)
    updates = []
    for line in sections.get("PKGS", []):
        if "/" not in line or "[" not in line:
            continue
        parts = line.split()
        name, _, source = parts[0].partition("/")
        updates.append({
            "name": name,
            "version": parts[1] if len(parts) > 1 else "",
            "security": "-security" in source,
        })
    up = (sections.get("UP") or ["0"])[0].strip()
    return {
        "online": True,
        "os_name": (sections.get("OS") or [""])[0].strip(),
        "uptime": int(up) if up.isdigit() else 0,
        "reboot_required": (sections.get("REBOOT") or ["no"])[0].strip() == "yes",
        "updates": updates,
    }


def _linux_update(s, log):
    t = ssh_connect(s)
    try:
        log("$ apt-get update")
        rc, _ = ssh_run(t, s, "apt-get update -o DPkg::Lock::Timeout=120", sudo=True,
                        on_output=lambda x: log(x, nl=False), idle_timeout=600)
        if rc != 0:
            raise RemoteError(f"apt-get update mislukt (exit {rc})")
        log("\n$ apt-get upgrade --with-new-pkgs")
        rc, _ = ssh_run(t, s, _APT_UPGRADE, sudo=True, on_output=lambda x: log(x, nl=False))
        if rc != 0:
            raise RemoteError(f"apt-get upgrade mislukt (exit {rc})")
    finally:
        t.close()


# ------------------------------------------------------------ WinRM / Windows

def win_ps(s: dict, script: str) -> str:
    try:
        c = Client(
            s["host"], username=s["username"], password=s["password"], port=s["port"],
            ssl=bool(s["winrm_ssl"]), cert_validation=bool(s["winrm_verify"]),
            auth="ntlm", connection_timeout=20,
        )
        out, streams, had_errors = c.execute_ps(script)
    except Exception as e:
        msg = str(e)
        low = msg.lower()
        if "failed to establish" in low or "timed out" in low or "max retries" in low:
            raise RemoteError(f"Geen WinRM-verbinding met {s['host']}:{s['port']} (staat WinRM aan en is de poort open?)")
        if "authenticate" in low or "401" in low or "credentials" in low or "access is denied" in low:
            raise RemoteError(
                "Windows weigert de aanmelding. Controleer: (1) gebruikersnaam en wachtwoord — lokaal account als "
                "SERVERNAAM\\gebruiker, domeinaccount als DOMEIN\\gebruiker; (2) het account is lid van Administrators; "
                "(3) bij een lokaal account anders dan 'Administrator': LocalAccountTokenFilterPolicy=1 (zie README)."
            )
        raise RemoteError(f"WinRM-fout: {msg[:400]}")
    if had_errors:
        raise RemoteError("PowerShell-fout: " + "; ".join(str(e) for e in streams.error))
    return out


_WIN_CHECK = r"""
$ErrorActionPreference='Stop'
$s=New-Object -ComObject Microsoft.Update.Session
$r=$s.CreateUpdateSearcher().Search('IsInstalled=0 and IsHidden=0')
$u=@($r.Updates|ForEach-Object{@{
  name=$_.Title
  version=(@($_.KBArticleIDs|ForEach-Object{"KB$_"}) -join ', ')
  security=[bool]($_.MsrcSeverity -or @($_.Categories|Where-Object{$_.Name -match 'Security|Beveiliging'}).Count)
}})
$rb=(Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') -or (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')
$o=Get-CimInstance Win32_OperatingSystem
@{updates=$u;reboot_required=[bool]$rb;os_name=$o.Caption;uptime=[int]((Get-Date)-$o.LastBootUpTime).TotalSeconds}|ConvertTo-Json -Depth 4 -Compress
"""

# Windows Update mag niet downloaden/installeren vanuit een WinRM-sessie.
# Daarom draait de installatie als geplande taak onder SYSTEM en lezen wij het logbestand uit.
_WIN_INSTALL = r"""
$log='C:\ProgramData\ServerBeheer\install.log'
function L($m){ "$(Get-Date -Format 'HH:mm:ss') $m" | Add-Content -Path $log -Encoding UTF8 }
try {
  $s=New-Object -ComObject Microsoft.Update.Session
  L 'Zoeken naar updates...'
  $r=$s.CreateUpdateSearcher().Search('IsInstalled=0 and IsHidden=0')
  if($r.Updates.Count -eq 0){ L 'Geen updates beschikbaar.' }
  else {
    $c=New-Object -ComObject Microsoft.Update.UpdateColl
    foreach($u in $r.Updates){ if(-not $u.EulaAccepted){$u.AcceptEula()}; [void]$c.Add($u); L "  - $($u.Title)" }
    L "Downloaden van $($c.Count) update(s)..."
    $d=$s.CreateUpdateDownloader(); $d.Updates=$c; [void]$d.Download()
    L 'Installeren...'
    $i=$s.CreateUpdateInstaller(); $i.Updates=$c; $res=$i.Install()
    L "Klaar. ResultCode=$($res.ResultCode) HerstartNodig=$($res.RebootRequired)"
    if($res.ResultCode -ge 4){ L 'FOUT: installatie mislukt of afgebroken' }
  }
} catch { L "FOUT: $_" } finally { L '##DONE##' }
"""

_WIN_START = (
    r"""
$ErrorActionPreference='Stop'
$d='C:\ProgramData\ServerBeheer'
New-Item -ItemType Directory -Force $d | Out-Null
Remove-Item "$d\install.log" -ErrorAction SilentlyContinue
Set-Content -Path "$d\install.ps1" -Encoding UTF8 -Value @'
"""
    + _WIN_INSTALL
    + r"""
'@
$a=New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$d\install.ps1`""
$p=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -RunLevel Highest
Register-ScheduledTask -TaskName 'ServerBeheer-Update' -Action $a -Principal $p -Force | Out-Null
Start-ScheduledTask -TaskName 'ServerBeheer-Update'
"""
)

_WIN_POLL = r"$l='C:\ProgramData\ServerBeheer\install.log'; if(Test-Path $l){Get-Content $l -Raw -Encoding UTF8}"
_WIN_CLEANUP = "Unregister-ScheduledTask -TaskName 'ServerBeheer-Update' -Confirm:$false -ErrorAction SilentlyContinue"


def _win_check(s, log):
    log("Windows Update doorzoeken (kan enkele minuten duren)…")
    data = json.loads(win_ps(s, _WIN_CHECK))
    updates = data.get("updates") or []
    if isinstance(updates, dict):
        updates = [updates]
    return {
        "online": True,
        "os_name": data.get("os_name", ""),
        "uptime": int(data.get("uptime") or 0),
        "reboot_required": bool(data.get("reboot_required")),
        "updates": updates,
    }


def _win_update(s, log):
    log("Installatietaak starten op de server…")
    win_ps(s, _WIN_START)
    seen, failures, deadline = 0, 0, time.time() + 4 * 3600
    while True:
        time.sleep(10)
        if time.time() > deadline:
            raise RemoteError("Installatie duurde langer dan 4 uur; controleer de server handmatig")
        try:
            text = win_ps(s, _WIN_POLL) or ""
            failures = 0
        except RemoteError as e:
            failures += 1
            if failures >= 12:
                raise RemoteError(f"Verbinding tijdens de installatie verloren: {e}")
            continue
        if len(text) > seen:
            log(text[seen:].replace("##DONE##", "").rstrip("\r\n"))
            seen = len(text)
        if "##DONE##" in text:
            break
    try:
        win_ps(s, _WIN_CLEANUP)
    except RemoteError:
        pass
    if "FOUT:" in text:
        raise RemoteError("De installatie meldde een fout (zie log hierboven)")


# ------------------------------------------------------------------- publiek

def check(s, log) -> dict:
    return _win_check(s, log) if s["os"] == "windows" else _linux_check(s, log)


def update(s, log) -> None:
    _win_update(s, log) if s["os"] == "windows" else _linux_update(s, log)


def reboot(s, log) -> None:
    log("Herstart-opdracht versturen…")
    if s["os"] == "windows":
        win_ps(s, "Restart-Computer -Force")
        return
    t = ssh_connect(s)
    try:
        rc, out = ssh_run(t, s, "shutdown -r now", sudo=True, idle_timeout=30)
        if rc not in (0, -1) and out.strip():
            raise RemoteError(f"Herstarten mislukt (exit {rc}): {out.strip()}")
    except RemoteError:
        raise
    except Exception:
        pass  # verbinding valt weg zodra de server afsluit
    finally:
        t.close()


def wait_online(s, log, timeout=900) -> None:
    log("Wachten tot de server weer online is…")
    time.sleep(30)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if s["os"] == "windows":
                win_ps(s, "'ok'")
            else:
                ssh_connect(s).close()
            log("Server is weer online.")
            return
        except Exception:
            time.sleep(10)
    raise RemoteError(f"Server kwam niet binnen {timeout // 60} minuten terug online")
