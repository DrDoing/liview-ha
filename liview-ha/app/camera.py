"""Zugriff auf die Reolink-Kamera.

Hauptweg ist die HTTP-API (cmd=Login liefert ein Token, cmd=Snap ein JPEG in
voller Aufloesung). Klappt das nicht, holt ffmpeg ein Einzelbild aus dem
RTSP-Hauptstrom.
"""

import argparse
import io
import logging
import secrets
import subprocess
import sys
import time
from urllib.parse import quote

import httpx

from . import config

log = logging.getLogger(__name__)

# Token etwas vor Ablauf erneuern, damit kein Snap mit totem Token rausgeht.
TOKEN_MARGIN_SECONDS = 120


class CameraError(Exception):
    pass


class ReolinkCamera:
    def __init__(self, opts: config.Options):
        self.opts = opts
        self.base = f"{opts.camera_protocol}://{opts.camera_host}/cgi-bin/api.cgi"
        # Reolink nutzt bei HTTPS ein selbstsigniertes Zertifikat.
        self.client = httpx.Client(timeout=20, verify=False)
        self.token: str | None = None
        self.token_valid_until = 0.0

    def close(self) -> None:
        if self.token:
            try:
                self._command("Logout", {})
            except Exception:  # noqa: BLE001 - beim Beenden egal
                pass
        self.client.close()

    def _command(self, cmd: str, param: dict) -> dict:
        params = {"cmd": cmd}
        if self.token:
            params["token"] = self.token
        body = [{"cmd": cmd, "action": 0, "param": param}]
        response = self.client.post(self.base, params=params, json=body)
        response.raise_for_status()
        answer = response.json()[0]
        if answer.get("code") != 0:
            raise CameraError(f"{cmd} abgelehnt: {answer.get('error')}")
        return answer["value"]

    def _login(self) -> None:
        self.token = None
        value = self._command(
            "Login",
            {"User": {"Version": "0", "userName": self.opts.camera_username,
                      "password": self.opts.camera_password}},
        )
        token = value["Token"]
        self.token = token["name"]
        self.token_valid_until = time.monotonic() + int(token["leaseTime"]) - TOKEN_MARGIN_SECONDS
        log.debug("Neues Token, gueltig %s s", token["leaseTime"])

    def _ensure_token(self) -> None:
        if not self.token or time.monotonic() >= self.token_valid_until:
            self._login()

    def snapshot_http(self) -> bytes:
        self._ensure_token()
        params = {"cmd": "Snap", "channel": self.opts.camera_channel,
                  "rs": secrets.token_hex(8), "token": self.token}
        response = self.client.get(self.base, params=params)
        response.raise_for_status()
        if response.headers.get("content-type", "").startswith("image/"):
            return response.content
        # Fehler kommen als JSON, meist ein abgelaufenes Token: einmal neu anmelden.
        log.info("Snap lieferte kein Bild (%s), melde neu an", response.text[:200])
        self._login()
        params["token"] = self.token
        response = self.client.get(self.base, params=params)
        response.raise_for_status()
        if not response.headers.get("content-type", "").startswith("image/"):
            raise CameraError(f"Snap lieferte kein Bild: {response.text[:200]}")
        return response.content

    def snapshot_rtsp(self) -> bytes:
        user = quote(self.opts.camera_username, safe="")
        password = quote(self.opts.camera_password, safe="")
        stream = f"Preview_{self.opts.camera_channel + 1:02d}_main"
        url = f"rtsp://{user}:{password}@{self.opts.camera_host}:554/{stream}"
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
             "-i", url, "-frames:v", "1", "-q:v", "2", "-f", "image2", "pipe:1"],
            capture_output=True, timeout=30, check=False,
        )
        if result.returncode != 0 or not result.stdout:
            raise CameraError(f"RTSP-Einzelbild fehlgeschlagen: {result.stderr.decode(errors='replace')[:300]}")
        return result.stdout

    def snapshot(self) -> bytes:
        try:
            return self.snapshot_http()
        except (httpx.HTTPError, CameraError, ValueError, KeyError) as exc:
            log.warning("HTTP-Snapshot fehlgeschlagen (%s), versuche RTSP", exc)
            try:
                return self.snapshot_rtsp()
            except (CameraError, OSError, subprocess.TimeoutExpired) as rtsp_exc:
                raise CameraError(f"HTTP: {exc} / RTSP: {rtsp_exc}") from rtsp_exc


def _test() -> int:
    from PIL import Image

    opts = config.load()
    camera = ReolinkCamera(opts)
    try:
        started = time.monotonic()
        data = camera.snapshot()
        elapsed = time.monotonic() - started
    finally:
        camera.close()
    image = Image.open(io.BytesIO(data))
    opts.storage_path.mkdir(parents=True, exist_ok=True)
    target = opts.storage_path / "kamera-test.jpg"
    target.write_bytes(data)
    print(f"Bild: {image.width} x {image.height}, {len(data) / 1e6:.1f} MB, {elapsed:.1f} s -> {target}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kamera-Test")
    parser.add_argument("--test", action="store_true", help="ein Bild holen und Groesse ausgeben")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.test:
        sys.exit(_test())
    parser.print_help()
