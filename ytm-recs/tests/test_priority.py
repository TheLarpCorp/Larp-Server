import threading
import time
from types import SimpleNamespace

from ytm_recs.downloader import Downloader
from ytm_recs.tagging import parse_track_number


def test_parse_track_number():
    assert parse_track_number(["05/12"]) == 5
    assert parse_track_number([(7, 12)]) == 7
    assert parse_track_number("3") == 3
    assert parse_track_number(None) is None


class FakeDownloader(Downloader):
    """Real scheduler, fake work: records the order items are processed in."""

    def __init__(self, tmp_path):
        self.order, self.gate = [], threading.Event()
        cfg = SimpleNamespace(music_dir=tmp_path, download_temp_dir=tmp_path, config_dir=tmp_path)
        super().__init__(cfg, call=None)

    def _one(self, item, covers):
        self.gate.wait(5)
        self.order.append(item["video_id"])
        item["state"] = "failed"   # no download, no import wait, no sleep


def test_now_job_jumps_ahead_of_running_radio_job(tmp_path):
    d = FakeDownloader(tmp_path)
    radio = d.submit_many(["r1", "r2", "r3", "r4"], label="radio:x", priority="normal")
    time.sleep(0.2)                      # worker has claimed r1 and is blocked in it
    one = d.submit_many(["click"])       # 1 id -> priority "now" by default
    assert radio["priority"] == "normal" and one["priority"] == "now"
    d.gate.set()
    for _ in range(100):
        if d.jobs[radio["job_id"]].finished:
            break
        time.sleep(0.05)
    assert d.order == ["r1", "click", "r2", "r3", "r4"]   # r1 in progress finishes; nothing cancelled
    assert d.jobs[one["job_id"]].finished <= d.jobs[radio["job_id"]].finished
    assert d.jobs[one["job_id"]].as_dict()["state"] == "finished"
