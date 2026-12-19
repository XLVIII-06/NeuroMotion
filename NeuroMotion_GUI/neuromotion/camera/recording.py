"""Write the camera's MJPEG packets directly to AVI, plus a host time log."""

import csv
import hashlib
import json
import shutil
import zlib
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
FIELDS = ("index", "sdk_number", "host_ns", "relative_ms", "sdk_filetime", "bytes", "crc32")


def save_json(path, content):
    path.write_text(
        json.dumps(content, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )


def stamp():
    return datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")


def packet_row(index, packet, origin):
    return (
        index,
        packet.number,
        packet.arrival_ns,
        f"{(packet.arrival_ns - origin) / 1e6:.4f}",
        packet.filetime,
        len(packet.data),
        f"{zlib.crc32(packet.data):08x}",
    )


def decode(mode, packet, small=False):
    buf = np.frombuffer(packet.data, np.uint8)
    if mode.fourcc == "MJPG":
        flag = cv2.IMREAD_REDUCED_COLOR_2 if small else cv2.IMREAD_COLOR
        image = cv2.imdecode(buf, flag)
    else:
        raw = buf.reshape(mode.height, mode.width, 2)
        image = cv2.cvtColor(raw, cv2.COLOR_YUV2BGR_YUY2)
        if small:
            image = cv2.resize(image, (mode.width // 2, mode.height // 2))
    if image is None:
        raise ValueError("Frame could not be decoded")
    return image


class Clip:
    def __init__(self, base, mode, start_ns, **metadata):
        if mode.fourcc != "MJPG":
            raise ValueError("Recording needs a native MJPG mode")
        self.base = Path(base)
        self.base.parent.mkdir(parents=True, exist_ok=True)
        self.video = self.base.with_name(self.base.name+".avi")
        self.log = self.base.parent/"camera_logs"/(self.base.name+".csv")
        self.log.parent.mkdir(exist_ok=True)
        self.sidecar = self.log.with_suffix(".json")
        if any(p.exists() for p in (self.video, self.log, self.sidecar)):
            raise FileExistsError(self.base)
        self.check_space()
        self.start = start_ns
        self.first = self.last = self.last_id = self.stop = None
        self.n = self.gaps = self.pre = self.post = self.longest = 0
        self.mode = mode
        self.metadata = metadata
        self.digest = hashlib.sha256()
        self.writer = cv2.VideoWriter(
            str(self.video),
            cv2.CAP_FFMPEG,
            cv2.VideoWriter_fourcc(*"MJPG"),
            mode.fps,
            (mode.width, mode.height),
            [cv2.VIDEOWRITER_PROP_RAW_VIDEO, 1, cv2.VIDEOWRITER_PROP_KEY_INTERVAL, 1],
        )
        if not self.writer.isOpened():
            raise OSError(f"Cannot open raw MJPG writer: {self.video}")
        try:
            self.file = self.log.open("x", newline="", encoding="utf-8")
            self.csv = csv.writer(self.file)
            self.csv.writerow(FIELDS)
        except BaseException:
            self.writer.release()
            raise

    def check_space(self):
        if shutil.disk_usage(self.base.parent).free < 512 * 1024**2:
            raise OSError("Less than 512 MiB free, stopping capture")

    def append(self, packet):
        if not packet.data.startswith(b"\xff\xd8"):
            raise ValueError("Invalid MJPG frame header")
        if self.n % 120 == 0:
            self.check_space()
        self.writer.write(np.frombuffer(packet.data, np.uint8).reshape(1, -1))
        self.digest.update(packet.data)
        self.csv.writerow(packet_row(self.n, packet, self.start))
        ts = packet.arrival_ns
        if self.n:
            if packet.number is not None:
                self.gaps += int(packet.number != self.last_id + 1)
            self.longest = max(self.longest, ts - self.last)
        else:
            self.first = ts
        self.pre += int(ts < self.start)
        self.post += int(self.stop is not None and ts >= self.stop)
        self.last_id, self.last = packet.number, ts
        self.n += 1

    def close(self, reason="stop"):
        try:
            self.writer.release()
        finally:
            self.file.close()
        span = (self.last - self.first) / 1e9 if self.n else 0
        result = dict(
            self.metadata,
            video=self.video.name,
            mode=self.mode.info(),
            start_ns=self.start,
            stop_ns=self.stop,
            reason=reason,
            frames=self.n,
            first_ns=self.first,
            last_ns=self.last,
            pre_frames=self.pre,
            post_frames=self.post,
            fps=(self.n - 1) / span if span > 0 else None,
            span_s=span,
            max_host_interval_ms=self.longest / 1e6,
            sdk_id_breaks=self.gaps if self.last_id is not None else None,
            file_bytes=self.video.stat().st_size,
            packet_sha256=self.digest.hexdigest(),
        )
        save_json(self.sidecar, result)
        return result


def verify(video):
    """Demux, compare the ordered bitstream, then independently decode to EOF."""
    video = Path(video)
    log_path = video.parent/"camera_logs"/(video.stem+".csv")
    info = json.loads(log_path.with_suffix(".json").read_text(encoding="utf-8"))
    raw = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG)
    digest = hashlib.sha256()
    count = 0
    try:
        if not raw.isOpened() or not raw.set(cv2.CAP_PROP_FORMAT, -1):
            raise OSError(f"Cannot demux {video}")
        while True:
            ok, packet = raw.read()
            if not ok:
                break
            digest.update(packet)
            count += 1
    finally:
        raw.release()
    cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG)
    n = repeats = bad_shapes = 0
    prev = None
    means = []
    try:
        header_fps = cap.get(cv2.CAP_PROP_FPS)
        while True:
            ok, image = cap.read()
            if not ok:
                break
            if image.shape[:2] != (info["mode"]["height"], info["mode"]["width"]):
                bad_shapes += 1
            if prev is not None and np.array_equal(image, prev):
                repeats += 1
            if n % 30 == 0:
                means.append(float(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).mean()))
            prev = image
            n += 1
    finally:
        cap.release()
    same = digest.hexdigest() == info["packet_sha256"]
    with log_path.open(encoding="utf-8") as log:
        rows = sum(1 for _ in csv.DictReader(log))
    result = {
        "video": video.name,
        "header_fps": header_fps,
        "packets": count,
        "decoded": n,
        "csv_rows": rows,
        "original_bytes_match": same,
        "identical_adjacent_images": repeats,
        "wrong_size": bad_shapes,
        "sampled_gray_mean": float(np.mean(means)) if means else None,
        "ok": (n == count == rows == info["frames"] > 0 and same and bad_shapes == 0 and abs(header_fps-info["mode"]["fps"]) < .01),
    }
    save_json(log_path.with_suffix(".check.json"), result)
    return result


if __name__ == "__main__":
    import sys

    for path in sys.argv[1:]:
        print(verify(path))
