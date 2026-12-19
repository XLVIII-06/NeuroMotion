"""Continuous native MJPG capture for the NeuroMotion workbench and headless use."""

import argparse
import json
import socketserver
import threading
import time
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, field
from queue import Empty, Queue

from .control import HOST, PORT
from .nori import CallbackQueue, Camera, Mode
from .recording import Clip, stamp
from ..paths import app_root
from pathlib import Path
import os


@dataclass
class Request:
    text: str
    when: int = field(default_factory=time.perf_counter_ns)
    wall_ns: int = field(default_factory=time.time_ns)
    reply: Queue = field(default_factory=Queue)

    def answer(self, **values):
        self.reply.put(dict(ok=True, **values))

    def reject(self, error):
        self.reply.put({"ok": False, "error": str(error)})


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(3)
        try:
            line = self.rfile.readline(128)
            if not line.endswith(b"\n"):
                raise ValueError("Send one short newline-terminated command")
            request = self.server.engine.submit(line.decode("ascii"))
            response = request.reply.get(timeout=7)
        except Empty:
            response = {"ok": False, "error": "Recorder did not respond in time. Check STATUS."}
        except (ValueError, OSError) as err:
            response = {"ok": False, "error": str(err)}
        self.wfile.write((json.dumps(response) + "\n").encode("ascii"))


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True


def validate_name(name):
    if name and (name != name.strip() or name.endswith('.') or
                 any(c in name for c in '/\\:*?"<>|') or getattr(os.path, 'isreserved', lambda n: Path(n).is_reserved())(name)):
        raise ValueError('请填写有效 Block 名，不含路径或扩展名')


class Recorder:
    def __init__(self, pad_ms=250, size=(1280,960), fps=120, out=None, name='', remote=True):
        if not (0 <= pad_ms <= 2000 and 1 <= fps <= 120):
            raise ValueError('帧率应为 1–120，缓冲应为 0–2000 ms')
        validate_name(name)
        self.size, self.target, self.name, self.remote = size, fps, name, remote
        self.mode = None
        self.result = None
        self.pad = pad_ms * 1_000_000
        self.out = Path(out) if out else app_root()/"recordings"
        self.commands = Queue()
        self.quit = threading.Event()
        self.state = "opening"
        self.pending_stop = self.clip = self.latest = self.last_video = self.error = None
        self.recent = deque(maxlen=360)
        self.manual = ExitStack()
        self.fps = self.frames = 0
        self.settings = {}
        self.status = self.snapshot()

    def submit(self, text):
        request = Request(text.strip().upper())
        if self.quit.is_set() or self.error:
            request.reject(self.error or "Recorder is closing")
        else:
            self.commands.put(request)
        return request

    def snapshot(self):
        return {
            "state": self.state,
            "last_result": self.result,
            "mode": self.mode.info() if self.mode else None,
            "rate_ok": abs(self.fps-self.target) <= self.target*.05,
            "fps": round(self.fps, 2),
            "pad_ms": self.pad // 1_000_000,
            "frames": self.clip.n if self.clip else 0,
            "settings": self.settings,
            "video": str(self.clip.video) if self.clip else self.last_video,
        }

    def rearm(self):
        self.state = "warming"
        self.recent.clear()
        self.fps_start = None
        self.frames = self.fps = 0
        self.ready_ns = time.perf_counter_ns() + max(self.pad, 1_000_000_000)

    def handle(self, req):
        parts = req.text.split()
        if req.text == "STATUS":
            req.answer(**self.snapshot())
        elif req.text == "QUIT" and self.state == "ready":
            self.quit.set()
            req.answer(state="closing")
        elif req.text == "STOP":
            if self.state != "recording":
                req.reject("STOP requires a recording")
                return
            self.state = "finishing"
            self.clip.stop = req.when
            self.clip.metadata["stop_unix_ns"] = req.wall_ns
            self.pending_stop = req
        elif self.state != "ready":
            req.reject(f"Recorder is {self.state}. Wait for ready.")
        elif req.text == "START":
            if not self.snapshot()['rate_ok']:
                req.reject("实收帧率偏差超过 5%，请调整曝光或帧率并等待稳定")
                return
            name = self.name or stamp()
            validate_name(name)
            base = self.out / name
            if any(base.with_name(base.name+ext).exists() for ext in ('.avi','.mp4')) or any(
                    (self.out/'camera_logs'/(name+ext)).exists() for ext in ('.csv','.json')):
                req.reject("同名视频已存在，请更换 Block 名")
                return
            self.clip = Clip(
                base,
                self.mode,
                req.when,
                device=self.camera.device,
                start_unix_ns=req.wall_ns,
                pad_ms=self.pad // 1_000_000,
                controls=self.settings,
                method="SDK callback", native_mode=self.native.info(),
            )
            for packet in self.recent:
                if packet.arrival_ns >= req.when - self.pad:
                    self.clip.append(packet)
            self.state = "recording"
            req.answer(**self.snapshot(), start_ns=req.when)
        elif req.text == "RESTORE" or (len(parts) == 3 and parts[0] == "SET"):
            if parts[0] == "SET":
                us, gain = map(int, parts[1:])
                if not (1 <= us <= 8333 and 0 <= gain <= 255):
                    raise ValueError("SET requires 1..8333 us and UVC gain 0..255")
            self.manual.close()
            try:
                if parts[0] == "SET":
                    self.manual.enter_context(self.camera.manual(us, gain))
            finally:
                self.settings = self.camera.settings()
                self.rearm()
            req.answer(**self.snapshot())
        else:
            req.reject("Expected STATUS, START, STOP, SET us gain or RESTORE")

    def finish(self, reason):
        if not self.clip:
            return
        clip, self.clip = self.clip, None
        self.last_video = str(clip.video)
        self.result = result = clip.close(reason)
        self.state = "ready"
        self.status = self.snapshot()
        if self.pending_stop:
            if reason == "stop":
                self.pending_stop.answer(state=self.state, video=self.last_video, result=result)
            else:
                self.pending_stop.reject("Recording interrupted: " + reason)
            self.pending_stop = None
        print(f"{reason}: {clip.video} ({clip.n} frames)", flush=True)

    def process(self, packet):
        now = packet.arrival_ns
        self.latest = packet
        if self.state == "warming" and now >= self.ready_ns and self.fps:
            self.state = "ready"
            print("READY", flush=True)
        self.recent.append(packet)
        while self.recent and self.recent[0].arrival_ns < now - self.pad - 100_000_000:
            self.recent.popleft()
        if self.clip and now >= self.clip.start - self.pad:
            if self.clip.stop is not None and now >= self.clip.stop + self.pad:
                self.finish("stop")
            else:
                self.clip.append(packet)
        if self.fps_start is None:
            self.fps_start = now
            self.frames = -1
        self.frames += 1
        elapsed = now - self.fps_start
        if elapsed >= 900_000_000:
            self.fps = self.frames * 1e9 / elapsed
            self.fps_start, self.frames = now, 0
        self.status = self.snapshot()

    def capture(self):
        self.out.mkdir(parents=True, exist_ok=True)
        with Camera() as self.camera:
            self.native = next((m for m in self.camera.modes if m.fourcc == 'MJPG'
                                and (m.width,m.height) == self.size and m.fps >= self.target), None)
            if self.native is None:
                raise ValueError('相机不支持所选 MJPG 分辨率和帧率')
            timed = self.native.fps != self.target
            self.mode = Mode(self.native.fmt, *self.size, self.target)
            source = CallbackQueue(self.native)
            trigger, hz = ('software', self.target) if timed else ('free', None)
            with self.camera.stream(self.native, trigger, hz, source.callback), self.manual:
                if timed:
                    self.manual.enter_context(self.camera.manual(1000, 110))
                self.settings = self.camera.settings()
                self.rearm()
                last = time.perf_counter_ns()
                try:
                    while not self.quit.is_set():
                        packet = source.read(self.mode)
                        if not self.commands.empty():
                            req = self.commands.get_nowait()
                            try:
                                self.handle(req)
                            except ValueError as exc:
                                req.reject(exc)
                            except Exception as exc:
                                req.reject(exc)
                                raise
                            self.status = self.snapshot()
                        if packet:
                            last = packet.arrival_ns
                            self.process(packet)
                        elif time.perf_counter_ns() - last > 3_000_000_000:
                            raise TimeoutError("Camera stream stalled")
                except BaseException:
                    self.finish("error")
                    raise
                finally:
                    self.finish("close")

    def run(self):
        try:
            if not self.remote:
                self.capture()
                return
            with Server((HOST, PORT), Handler) as server:
                server.engine = self
                listener = threading.Thread(target=server.serve_forever, daemon=True)
                listener.start()
                try:
                    self.capture()
                finally:
                    server.shutdown()
                    listener.join()
        except Exception as exc:  # noqa: BLE001 - deliver worker failures to the UI and CLI
            self.error = str(exc) or type(exc).__name__
            print("Recorder error:", self.error, flush=True)
        finally:
            self.quit.set()
            if self.pending_stop:
                self.pending_stop.reject(self.error or "Recorder closed")
            while not self.commands.empty():
                self.commands.get_nowait().reject(self.error or "Recorder closed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", default="1280x960")
    parser.add_argument("--fps", type=int, default=120)
    parser.add_argument("--pad-ms", type=int, default=250)
    parser.add_argument("--output", type=Path)
    opt = parser.parse_args()
    recorder = Recorder(opt.pad_ms, tuple(map(int,opt.size.split("x"))), opt.fps, opt.output)
    try:
        recorder.run()
    except KeyboardInterrupt:
        pass
    if recorder.error:
        raise RuntimeError(recorder.error)
