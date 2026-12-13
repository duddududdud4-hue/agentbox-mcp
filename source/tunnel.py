"""
Cloudflare Quick Tunnel Manager.
Spawns 'cloudflared' with HTTP/2 and no-chunked-encoding for maximum SSE stability.
Uses a dedicated logfile to avoid Windows pipe-buffering issues.
"""

import asyncio
import base64
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import json
import time
from urllib.parse import urlparse
import httpx
import psutil
from typing import Optional
from app_config import app_directory, data_directory


def binary_path(name):
    for candidate in (app_directory() / (name + ".exe"), app_directory() / "bin" / (name + ".exe")):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)

logger = logging.getLogger("mcp_tunnel")


def _tunnel_failure(service: str, text: str) -> RuntimeError:
    """Keep full diagnostics in the tunnel log and show a concise useful error."""
    logger.info("Подробности запуска %s:\n%s", service, text[-12000:])
    code = re.search(r"ERR_NGROK_\d+", text)
    if code and code.group() == "ERR_NGROK_334":
        return RuntimeError("Домен ngrok уже занят другим туннелем (ERR_NGROK_334). "
            "Остановите прежний запуск или выберите другой домен/Cloudflare в настройках. Локальный сервер работает.")
    if code and code.group() == "ERR_NGROK_108":
        return RuntimeError("Достигнут лимит одновременных процессов ngrok (ERR_NGROK_108). "
            "Остановите лишний процесс ngrok или выберите Cloudflare. Локальный сервер работает.")
    if code and code.group() in ("ERR_NGROK_105", "ERR_NGROK_4018"):
        return RuntimeError(f"ngrok не авторизовался ({code.group()}). Проверьте токен ngrok в настройках. Локальный сервер работает.")
    message = ""
    for line in text.splitlines():
        try:
            item = json.loads(line)
            if item.get("lvl") in ("eror", "error", "crit"):
                message = item.get("err") or item.get("msg", "")
        except (ValueError, AttributeError):
            pass
    message = re.sub(r"\s+", " ", message).strip()[:250]
    return RuntimeError(f"Не удалось открыть туннель {service}. " + (message + ". " if message else "") +
                        "Подробности в журнале. Локальный сервер работает.")


CLOUDFLARE_KEEP_SECONDS = 600


class _AttachedProcess:
    """Popen-like view of a cloudflared left running by an earlier server run."""

    def __init__(self, process: psutil.Process):
        self._process = process
        self.pid = process.pid

    def poll(self):
        try:
            return None if self._process.is_running() and self._process.status() != psutil.STATUS_ZOMBIE else 0
        except psutil.Error:
            return 0

    def terminate(self):
        try:
            self._process.terminate()
        except psutil.Error:
            pass

    def kill(self):
        try:
            self._process.kill()
            # Windows keeps the logfile locked until the process is gone; the next run reuses that file.
            self._process.wait(timeout=5)
        except (psutil.Error, psutil.TimeoutExpired):
            pass

    def wait(self, timeout=None):
        try:
            return self._process.wait(timeout=timeout)
        except psutil.Error:
            return 0


class CloudflareTunnel:
    """Manages cloudflared quick tunnel process and URL extraction.
    A quick tunnel's random URL cannot be recreated, so release() keeps the process for CLOUDFLARE_KEEP_SECONDS
    after the server stops; a server started within that time takes the same URL over."""

    # cloudflared reconnects to the edge by itself after a network switch, and a restart means a new URL.
    restart_after_failures = 8

    def __init__(self, local_port: int):
        self.local_port = local_port
        self.public_url: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.reused = False
        folder = data_directory() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        self.log_file = str(folder / f"cloudflare_{local_port}.log")
        self.state_file = data_directory() / f"cloudflare_{local_port}.json"
        # Without --config cloudflared loads ~/.cloudflared/config.yml. A named tunnel set up there for another
        # site brings its ingress rules, and its catch-all http_status:404 answered every quick-tunnel request
        # (2026-11-09). An own empty config keeps the quick tunnel independent of the user's other tunnels.
        self.config_file = data_directory() / "cloudflared_quick.yml"

    def _write_config(self) -> None:
        try:
            self.config_file.write_text("# AgentBox quick tunnel: keeps ~/.cloudflared/config.yml out.\n"
                                        "no-autoupdate: true\n", encoding="utf-8")
        except OSError as error:
            logger.warning("Could not write the cloudflared config: %s", error)

    def _save_state(self, release_at: Optional[float]) -> None:
        try:
            process = psutil.Process(self.process.pid)
            state = {"pid": process.pid, "create_time": process.create_time(), "url": self.public_url,
                     "port": self.local_port, "release_at": release_at}
            self.state_file.write_text(json.dumps(state), encoding="utf-8")
        except (psutil.Error, OSError, AttributeError) as error:
            logger.warning("Could not save the Cloudflare tunnel state: %s", error)

    def _forget_state(self) -> None:
        try:
            self.state_file.unlink()
        except OSError:
            pass

    def _kept_process(self) -> Optional[tuple[psutil.Process, str]]:
        """The cloudflared a previous run left for this port, if it is still ours and not past its keep time."""
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
            process = psutil.Process(int(state["pid"]))
            command = " ".join(process.cmdline()).lower()
            ours = (abs(process.create_time() - float(state["create_time"])) < 1
                    and process.name().lower().startswith("cloudflared")
                    and f"http://127.0.0.1:{self.local_port}" in command)
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            self._forget_state()
            return None
        if not ours:
            self._forget_state()
            return None
        release_at = state.get("release_at")
        if release_at and release_at < time.time():
            logger.info("The kept Cloudflare tunnel expired; stopping it")
            _AttachedProcess(process).kill()
            self._forget_state()
            return None
        return process, state["url"]

    async def _existing_tunnel(self) -> Optional[str]:
        kept = await asyncio.to_thread(self._kept_process)
        if not kept:
            return None
        process, url = kept
        if await asyncio.to_thread(probe_public_url, url) is False:
            logger.info("The kept Cloudflare tunnel %s does not answer; opening a new one", url)
            _AttachedProcess(process).kill()
            self._forget_state()
            return None
        self.process, self.public_url, self.reused = _AttachedProcess(process), url, True
        self._save_state(None)
        logger.info("Reusing the Cloudflare tunnel kept from the previous run: %s", url)
        return url

    @staticmethod
    def is_installed() -> bool:
        """Check if cloudflared binary is available in PATH."""
        return binary_path("cloudflared") is not None

    async def start(self, timeout: float = 25.0) -> str:
        """
        Start cloudflared tunnel and wait until the public URL is assigned.
        Returns the https://...trycloudflare.com URL.
        """
        if not self.is_installed():
            raise RuntimeError(
                "Error: 'cloudflared' binary is not found in system PATH. "
                "Please download it from https://github.com/cloudflare/cloudflared/releases"
            )
        existing = await self._existing_tunnel()
        if existing:
            return existing
        self.reused = False

        # cloudflared appends to its logfile. If the old file cannot be removed (still locked on Windows),
        # read only what the new process writes, or the first, dead URL of an earlier run would be returned.
        log_offset = 0
        if os.path.exists(self.log_file):
            try:
                os.remove(self.log_file)
            except OSError:
                try:
                    log_offset = os.path.getsize(self.log_file)
                except OSError:
                    pass

        self._write_config()
        # Using --protocol http2 and --no-chunked-encoding for reliable SSE streaming over TCP
        cmd = [
            binary_path("cloudflared"),
            "--config",
            str(self.config_file),
            "tunnel",
            "--url",
            f"http://127.0.0.1:{self.local_port}",
            "--protocol",
            "http2",
            "--no-chunked-encoding",
            "--logfile",
            self.log_file,
            "--no-autoupdate",
        ]

        logger.info(f"Starting cloudflared tunnel (HTTP/2 TCP) for port {self.local_port}...")

        creation_flags = 0
        if os.name == "nt":
            creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW

        self.process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags
        )

        pattern = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
        start_time = asyncio.get_running_loop().time()

        while (asyncio.get_running_loop().time() - start_time) < timeout:
            if self.process.poll() is not None:
                err_text = ""
                if os.path.exists(self.log_file):
                    try:
                        with open(self.log_file, "r", encoding="utf-8", errors="ignore") as f:
                            err_text = f.read()
                    except Exception:
                        pass
                raise _tunnel_failure("Cloudflare", err_text)

            if os.path.exists(self.log_file):
                try:
                    with open(self.log_file, "rb") as f:
                        f.seek(log_offset)
                        log_content = f.read().decode("utf-8", errors="ignore")
                    matches = pattern.findall(log_content)
                    if matches:
                        self.public_url = matches[-1]
                        self._save_state(None)
                        return self.public_url
                except Exception:
                    pass

            await asyncio.sleep(0.3)

        self.stop()
        raise TimeoutError("Cloudflare tunnel failed to establish a connection within timeout.")

    def release(self) -> None:
        """Server shutdown: leave cloudflared running so a restart keeps the URL, and stop it later if none comes."""
        if not self.process or self.process.poll() is not None or not self.public_url or os.name != "nt":
            self.stop()
            return
        release_at = time.time() + CLOUDFLARE_KEEP_SECONDS
        self._save_state(release_at)
        # Runs on after this server exits; does nothing if a newer run took the tunnel over (release_at reset).
        state = str(self.state_file).replace("'", "''")
        script = (f"Start-Sleep -Seconds {CLOUDFLARE_KEEP_SECONDS + 5}\n"
                  f"try {{ $s = Get-Content -Raw -LiteralPath '{state}' | ConvertFrom-Json }} catch {{ exit }}\n"
                  f"$p = Get-Process -Id {self.process.pid} -ErrorAction SilentlyContinue\n"
                  f"if ($s.pid -eq {self.process.pid} -and $s.release_at -and $s.release_at -le "
                  "[DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -and $p -and $p.ProcessName -like 'cloudflared*') {\n"
                  "  Stop-Process -Id $p.Id -Force\n"
                  f"  Remove-Item -LiteralPath '{state}' -ErrorAction SilentlyContinue\n}}\n")
        try:
            subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                              base64.b64encode(script.encode("utf-16-le")).decode()],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as error:
            logger.warning("Could not schedule the Cloudflare tunnel stop; stopping it now: %s", error)
            self.stop()
            return
        logger.info("Keeping the Cloudflare tunnel %s for %s s after shutdown", self.public_url, CLOUDFLARE_KEEP_SECONDS)
        self.process = None

    def stop(self) -> None:
        """Terminate the cloudflared process cleanly and remove temporary log."""
        if self.process:
            try:
                self.process.terminate()
                self.process.kill()
                self.process.wait(timeout=5)
            except Exception:
                pass
            self.process = None
        self._forget_state()

        if os.path.exists(self.log_file):
            try:
                os.remove(self.log_file)
            except Exception:
                pass


class NgrokTunnel:
    """Manages ngrok permanent static tunnel process and URL extraction."""

    def __init__(
        self,
        local_port: int,
        authtoken: Optional[str] = None,
        domain: Optional[str] = None
    ):
        self.local_port = local_port
        self.authtoken = authtoken.strip() if authtoken else None
        self.domain = domain.strip() if domain else None
        self.public_url: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.reused = False
        folder = data_directory() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        self.log_file = str(folder / f"ngrok_{local_port}.log")

    @staticmethod
    def get_binary_path() -> Optional[str]:
        """Find ngrok executable: checks current directory, then system PATH."""
        return binary_path("ngrok")

    @classmethod
    def is_installed(cls) -> bool:
        return cls.get_binary_path() is not None

    async def _existing_tunnel(self) -> Optional[str]:
        """Reuse only the explicitly configured HTTPS domain and identical local port.
        Probe APIs belonging to local ngrok processes; never stop those processes."""
        if not self.domain:
            return None
        expected = self.domain.replace("https://", "").replace("http://", "").rstrip("/").lower()
        ports = set()
        try:
            for connection in psutil.net_connections(kind="tcp"):
                if connection.status != psutil.CONN_LISTEN or not connection.laddr or not connection.pid:
                    continue
                if connection.laddr.ip not in ("127.0.0.1", "::1", "0.0.0.0"):
                    continue
                try:
                    if psutil.Process(connection.pid).name().lower() in ("ngrok", "ngrok.exe"):
                        ports.add(connection.laddr.port)
                except psutil.Error:
                    continue
        except psutil.Error:
            pass
        async with httpx.AsyncClient(trust_env=False, timeout=.8) as client:
            async def probe(port):
                try:
                    response = await client.get(f"http://127.0.0.1:{port}/api/tunnels")
                    response.raise_for_status()
                    for record in response.json().get("tunnels", []):
                        public = urlparse(record.get("public_url", ""))
                        address = record.get("config", {}).get("addr", "")
                        local = urlparse(address if "://" in address else "http://" + address)
                        if (public.scheme == "https" and public.netloc.lower() == expected and
                            not public.path.strip("/") and local.hostname in ("localhost", "127.0.0.1", "::1") and
                            local.port == self.local_port and not local.path.strip("/")):
                            return record["public_url"].rstrip("/")
                except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                    pass
                return None
            results = await asyncio.gather(*(probe(port) for port in sorted(ports)[:20]))
            return next((url for url in results if url), None)

    async def start(self, timeout: float = 25.0) -> str:
        """
        Start ngrok static tunnel and wait until the URL is assigned.
        Returns the permanent https://...ngrok-free.app (or custom) URL.
        """
        existing = await self._existing_tunnel()
        if existing:
            self.public_url, self.reused = existing, True
            logger.info("Используется уже работающий ngrok-туннель к порту %s", self.local_port)
            return existing
        ngrok_bin = self.get_binary_path()
        if not ngrok_bin:
            raise RuntimeError(
                "Error: 'ngrok' binary was not found. Please ensure ngrok.exe is in the project folder or PATH."
            )

        if os.path.exists(self.log_file):
            try:
                os.remove(self.log_file)
            except Exception:
                pass

        cmd = [
            ngrok_bin,
            "http",
            str(self.local_port),
            "--log", self.log_file,
            "--log-format", "json",
            "--log-level", "info",
        ]

        if self.authtoken:
            cmd.extend(["--authtoken", self.authtoken])

        if self.domain:
            clean_domain = self.domain.replace("https://", "").replace("http://", "").rstrip("/")
            cmd.extend(["--url", clean_domain])

        logger.info(f"Starting ngrok static tunnel for port {self.local_port} (domain: {self.domain or 'auto'})...")

        creation_flags = 0
        if os.name == "nt":
            creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW

        self.process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags
        )

        pattern = re.compile(r'"url"\s*:\s*"(https://[^"]+)"')
        start_time = asyncio.get_running_loop().time()

        while (asyncio.get_running_loop().time() - start_time) < timeout:
            if self.process.poll() is not None:
                err_text = ""
                if os.path.exists(self.log_file):
                    try:
                        with open(self.log_file, "r", encoding="utf-8", errors="ignore") as f:
                            err_text = f.read()
                    except Exception:
                        pass
                existing = await self._existing_tunnel()
                if existing:
                    self.stop()
                    self.public_url, self.reused = existing, True
                    return existing
                raise _tunnel_failure("ngrok", err_text)

            if os.path.exists(self.log_file):
                try:
                    with open(self.log_file, "r", encoding="utf-8", errors="ignore") as f:
                        log_content = f.read()
                    match = pattern.search(log_content)
                    if match:
                        self.public_url = match.group(1)
                        return self.public_url
                except Exception:
                    pass

            await asyncio.sleep(0.3)

        self.stop()
        raise TimeoutError("ngrok не подтвердил открытие туннеля за отведённое время. Проверьте журнал и интернет-соединение.")

    def stop(self) -> None:
        """Terminate the ngrok process cleanly and remove temporary log."""
        if self.reused:
            return
        if self.process:
            try:
                self.process.terminate()
                self.process.kill()
            except Exception:
                pass
            self.process = None

        if os.path.exists(self.log_file):
            try:
                os.remove(self.log_file)
            except Exception:
                pass


class TailscaleFunnel:
    """Publishes the local port through Tailscale Funnel on the machine's permanent *.ts.net name.
    Runs 'tailscale funnel' in the foreground: tailscaled drops the route when the process exits."""

    def __init__(self, local_port: int):
        self.local_port = local_port
        self.public_url: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.reused = False
        folder = data_directory() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        self.log_file = str(folder / f"tailscale_{local_port}.log")

    @staticmethod
    def get_binary_path() -> Optional[str]:
        """The installer adds Tailscale to PATH, but a program started earlier still has the old PATH."""
        found = binary_path("tailscale")
        if found:
            return found
        default = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")
        return default if os.path.isfile(default) else None

    @classmethod
    def is_installed(cls) -> bool:
        return cls.get_binary_path() is not None

    def _status(self, binary: str) -> dict:
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run([binary, "status", "--json"], capture_output=True, timeout=10,
                                    creationflags=creation_flags)
            return json.loads(result.stdout.decode("utf-8", errors="ignore") or "{}")
        except (OSError, subprocess.TimeoutExpired, ValueError):
            raise RuntimeError("Служба Tailscale не отвечает. Запустите Tailscale и попробуйте снова. Локальный сервер работает.")

    @staticmethod
    def _launch_tray(binary: str) -> bool:
        """Without unattended mode tailscaled stays in NoState until the tray app connects for the signed-in user,
        and the tray is not always started with Windows. Returns True when the tray was just started."""
        tray = os.path.join(os.path.dirname(binary), "tailscale-ipn.exe")
        if os.name != "nt" or not os.path.isfile(tray):
            return False
        for process in psutil.process_iter(["name"]):
            if (process.info["name"] or "").lower() == "tailscale-ipn.exe":
                return False
        logger.info("Tailscale is not connected and its tray app is not running; starting %s", tray)
        try:
            subprocess.Popen([tray], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as error:
            logger.warning("Could not start the Tailscale tray app: %s", error)
            return False
        return True

    async def start(self, timeout: float = 25.0) -> str:
        """Start the funnel and return https://<machine>.<tailnet>.ts.net."""
        binary = self.get_binary_path()
        if not binary:
            raise RuntimeError("Tailscale не установлен. Установите его с https://tailscale.com/download, "
                               "войдите в аккаунт и запустите сервер снова. Локальный сервер работает.")
        status = await asyncio.to_thread(self._status, binary)
        state = status.get("BackendState", "")
        if state in ("", "NoState", "Starting") and self._launch_tray(binary):
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while state != "Running" and loop.time() < deadline:
                await asyncio.sleep(1)
                status = await asyncio.to_thread(self._status, binary)
                state = status.get("BackendState", "")
        if state == "NeedsLogin":
            raise RuntimeError("Войдите в Tailscale (значок в трее → Log in) и запустите сервер снова. Локальный сервер работает.")
        if state != "Running":
            raise RuntimeError(f"Tailscale не подключён (состояние: {state or 'неизвестно'}). "
                               "Включите Tailscale в трее и запустите сервер снова. Локальный сервер работает.")
        host = (status.get("Self", {}).get("DNSName") or "").rstrip(".").lower()

        if os.path.exists(self.log_file):
            try:
                os.remove(self.log_file)
            except Exception:
                pass
        self._stop_stale_funnels()

        logger.info(f"Starting Tailscale Funnel for port {self.local_port} ({host or 'unknown host'})...")
        creation_flags = 0
        if os.name == "nt":
            creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        with open(self.log_file, "wb") as log:
            self.process = subprocess.Popen(
                [binary, "funnel", str(self.local_port)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=creation_flags
            )

        pattern = re.compile(r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b", re.IGNORECASE)
        consent = re.compile(r"https://login\.tailscale\.com/\S+")
        start_time = asyncio.get_running_loop().time()

        while (asyncio.get_running_loop().time() - start_time) < timeout:
            log_content = ""
            try:
                with open(self.log_file, "r", encoding="utf-8", errors="ignore") as f:
                    log_content = f.read()
            except Exception:
                pass
            link = consent.search(log_content)
            if link:
                # Funnel or HTTPS certificates are off for the tailnet; the CLI waits for the owner.
                self.stop()
                raise RuntimeError("Tailscale просит разрешить Funnel для этого компьютера. Откройте ссылку, "
                                   f"нажмите Enable и запустите сервер снова: {link.group(0)}")
            match = pattern.search(log_content)
            if match and "available on the internet" in log_content.lower():
                self.public_url = match.group(0).lower()
                return self.public_url
            if self.process.poll() is not None:
                self.process = None
                raise _tunnel_failure("Tailscale Funnel", log_content)
            await asyncio.sleep(0.3)

        self.stop()
        raise TimeoutError("Tailscale Funnel не подтвердил открытие туннеля за отведённое время. Проверьте журнал и интернет-соединение.")

    def _stop_stale_funnels(self) -> None:
        """A funnel left by a crashed or manually restarted server would compete for the same route."""
        own = self.process.pid if self.process else None
        for process in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                command = [part.lower() for part in process.info["cmdline"] or []]
                if (process.info["pid"] != own and (process.info["name"] or "").lower().startswith("tailscale")
                        and command[1:] == ["funnel", str(self.local_port)]):
                    logger.info("Stopping a stale Tailscale Funnel for port %s (pid %s)", self.local_port, process.info["pid"])
                    process.kill()
            except (psutil.Error, IndexError):
                pass

    def stop(self) -> None:
        """Terminate the funnel process; tailscaled removes the foreground route with it."""
        if self.process:
            try:
                self.process.terminate()
                self.process.kill()
            except Exception:
                pass
            self.process = None

        if os.path.exists(self.log_file):
            try:
                os.remove(self.log_file)
            except Exception:
                pass


DOH_RESOLVERS = ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve")


def _public_addresses(host: str) -> Optional[list[str]]:
    """Resolve through public DNS: on a tailnet the local resolver points *.ts.net at the private 100.x address,
    which never goes through Funnel. None means no resolver answered, so the internet itself is down."""
    for resolver in DOH_RESOLVERS:
        try:
            answer = httpx.get(resolver, params={"name": host, "type": "A"},
                               headers={"accept": "application/dns-json"}, timeout=8).json()
            return [record["data"] for record in answer.get("Answer", []) if record.get("type") == 1]
        except (httpx.HTTPError, ValueError, KeyError):
            continue
    return None


def _answers_health(host: str, address: str, timeout: float) -> bool:
    request = (f"GET /health HTTP/1.1\r\nHost: {host}\r\nUser-Agent: AgentBox-tunnel-check\r\n"
               "Connection: close\r\n\r\n").encode()
    try:
        with socket.create_connection((address, 443), timeout=timeout) as raw, \
                ssl.create_default_context().wrap_socket(raw, server_hostname=host) as connection:
            connection.sendall(request)
            reply = b""
            while len(reply) < 4096:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                reply += chunk
    except (OSError, ssl.SSLError):
        return False
    return reply.split(b"\r\n", 1)[0].split(b" ")[1:2] == [b"200"] and b"MCP AgentBox" in reply


def probe_public_url(url: str, timeout: float = 10.0) -> Optional[bool]:
    """Check the public route from the outside. True: it reaches this server; False: it does not;
    None: cannot tell because public DNS is unreachable."""
    host = urlparse(url).hostname
    if not host:
        return False
    addresses = _public_addresses(host)
    if addresses is None:
        return None
    return any(_answers_health(host, address, timeout) for address in addresses[:3])


def network_fingerprint() -> tuple:
    """Addresses of the network adapters that are up; it changes when Wi-Fi, a phone or a VPN takes over."""
    try:
        stats = psutil.net_if_stats()
        return tuple(sorted((name, item.address) for name, items in psutil.net_if_addrs().items()
                            if stats.get(name) and stats[name].isup
                            for item in items if item.family == socket.AF_INET and not item.address.startswith("127.")))
    except (psutil.Error, OSError):
        return ()


class TunnelWatchdog:
    """Keeps the public URL alive while the server runs. After a network switch the tunnel process may stay
    alive while the public route is dead (seen with Tailscale Funnel after USB tethering took over), so the
    route itself is checked from the outside, and the tunnel is restarted when it stops answering."""

    def __init__(self, tunnel, report, public_url: str = "", interval: float = 60.0, settle: float = 20.0,
                 grace: float = 90.0, tick: float = 10.0, recheck: float = 15.0, probe=probe_public_url, fingerprint=network_fingerprint):
        self.tunnel = tunnel
        self.report = report
        self.public_url = public_url
        self.interval, self.settle, self.grace, self.tick, self.recheck = interval, settle, grace, tick, recheck
        self.probe = probe
        self.fingerprint = fingerprint
        self.backoff = 60.0
        self.retry_at = 0.0

    def _process_exited(self) -> bool:
        process = getattr(self.tunnel, "process", None)
        return process is not None and process.poll() is not None

    async def _restart(self, reason: str) -> None:
        now = asyncio.get_running_loop().time
        logger.warning("Restarting the tunnel: %s", reason)
        self.report(self.public_url, "Туннель переподключается: " + reason)
        self.tunnel.stop()
        try:
            self.public_url = await self.tunnel.start(timeout=25)
        except Exception as error:
            logger.warning("Tunnel restart failed: %s", error)
            self.report("", str(error))
            self.retry_at = now() + self.backoff
            # Kept short: the usual cause (Tailscale not connected yet) clears on its own and the URL should follow soon.
            self.backoff = min(self.backoff * 2, 120.0)
            return
        logger.info("Tunnel is back: %s", self.public_url)
        self.report(self.public_url, "")
        self.retry_at = now() + 120.0
        self.backoff = 60.0

    async def run(self) -> None:
        while True:
            try:
                await self._watch()
            except asyncio.CancelledError:
                raise
            except Exception:
                # A failed status write or probe must not leave the tunnel unattended for the rest of the run.
                logger.exception("Tunnel watchdog error; continuing")
                await asyncio.sleep(self.tick)

    async def _watch(self) -> None:
        now = asyncio.get_running_loop().time
        fingerprint = await asyncio.to_thread(self.fingerprint)
        next_probe = now() + self.grace
        if not self.public_url:
            self.retry_at = now() + 30
        failures = 0
        while True:
            await asyncio.sleep(self.tick)
            current = await asyncio.to_thread(self.fingerprint)
            if current != fingerprint:
                fingerprint = current
                logger.info("Network changed; checking the public URL")
                next_probe = min(next_probe, now() + self.settle)
            if not self.public_url or self._process_exited():
                if now() >= self.retry_at:
                    await self._restart("процесс туннеля завершился" if self.public_url else "повторная попытка")
                    next_probe, failures = now() + self.grace, 0
                continue
            if now() < next_probe:
                continue
            reachable = await asyncio.to_thread(self.probe, self.public_url)
            if reachable is False:
                failures += 1
                logger.info("Public URL did not answer (%s in a row)", failures)
                if failures >= getattr(self.tunnel, "restart_after_failures", 2) and now() >= self.retry_at:
                    await self._restart("публичный адрес не отвечает")
                    next_probe, failures = now() + self.grace, 0
                else:
                    next_probe = now() + self.recheck
            else:
                failures = 0
                next_probe = now() + self.interval


def create_tunnel(
    local_port: int,
    tunnel_type: Optional[str] = None,
    ngrok_token: Optional[str] = None,
    ngrok_domain: Optional[str] = None
):
    """
    Factory function: returns TailscaleFunnel or NgrokTunnel when configured (ngrok also when
    token/domain provided in auto mode), otherwise falls back to CloudflareTunnel.
    """
    if tunnel_type == "tailscale":
        return TailscaleFunnel(local_port)
    if tunnel_type == "ngrok" or tunnel_type in (None, "auto") and (ngrok_token or ngrok_domain):
        return NgrokTunnel(local_port, authtoken=ngrok_token, domain=ngrok_domain)
    return CloudflareTunnel(local_port)
