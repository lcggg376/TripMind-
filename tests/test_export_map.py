import io

from PIL import Image
from app.planning import export_map


def test_map_with_recorded_paths_and_missing_data(monkeypatch):
    monkeypatch.setattr(export_map, "_static_base", lambda *args: None)
    plan = {"hotel_location": {"name": "民宿", "lng": 112.98, "lat": 28.20}}
    day = {"timeline": [
        {"name": "甲", "type": "attraction", "location": {"lng": 112.97, "lat": 28.19}},
        {"type": "note", "content": "注意"},
        {"name": "乙", "type": "attraction"},
    ], "transport_legs": [
        {"from_name": "民宿", "to_name": "甲", "from_location": {"lng": 112.98, "lat": 28.20},
         "geometry": [[[112.98, 28.20], [112.97, 28.19]]]},
        {"from_name": "甲", "to_name": "乙", "geometry": []},
    ]}
    result = export_map.make_day_map(plan, day)
    assert result and result.width == 1052 and result.height > 460
    assert export_map.make_day_map({}, {"timeline": [{"name": "未知"}]}) is None


def test_static_map_retries_and_reuses_success_without_mutating_cache(monkeypatch):
    monkeypatch.setenv("AMAP_API_KEY", "fixture")
    export_map._BASE_CACHE.clear()
    out = io.BytesIO()
    Image.new("RGB", (1024, 460), "#fafafa").save(out, format="PNG")
    calls = []

    class Response:
        headers = {"Content-Type": "image/png"}
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self, _): return out.getvalue()

    def fake_open(url, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise TimeoutError()
        return Response()

    monkeypatch.setattr(export_map, "urlopen", fake_open)
    first = export_map._static_base((112.97, 28.20), 13, 1024, 460)
    first.putpixel((0, 0), (0, 0, 0))
    second = export_map._static_base((112.97, 28.20), 13, 1024, 460)
    assert second.getpixel((0, 0)) == (250, 250, 250)
    assert calls == [7, 7]
