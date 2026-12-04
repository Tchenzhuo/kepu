"""Core invariants of the kepu pipeline (no Blender / network needed)."""
import json
from pathlib import Path

import pytest

from kepu.episode import Episode, lint_script
from kepu.render3d import kit_signature, resolve_cameras
from kepu.schemas import Line
from kepu.timeexpr import resolve
from kepu.timeline import build_timeline

EP = Path(__file__).resolve().parents[1] / "episodes" / "ice-slippery"


def fake_tts(script, dur=2.0):
    return {l.id: dict(dur=dur, words=[dict(w=c, t0=i * 0.2, t1=i * 0.2 + 0.2) for i, c in enumerate(l.text[:8])],
                       wav="x.wav", key="k") for l in script.all_lines()}


def test_timeline_contiguous_and_ordered():
    ep = Episode(EP)
    tl = build_timeline(ep.script, ep.storyboard, fake_tts(ep.script), 30)
    shots = tl["shots"]
    assert shots[0]["t0"] == 0
    for a, b in zip(shots, shots[1:]):
        assert abs(a["t1"] - b["t0"]) < 1e-6          # no gaps, no overlaps
    assert sum(s["frames"] for s in shots) == round(tl["duration"] * 30)
    lines = tl["lines"]
    assert all(a["t1"] <= b["t0"] for a, b in zip(lines, lines[1:]))
    lead = {s.id: max(0.0, s.audio_lead) for s in ep.storyboard.shots}
    for sh in shots:                                   # every anchored line starts inside its shot (a J-cut lets the
        for lid in sh["lines"]:                        # first line start up to audio_lead before the picture cut)
            l = next(x for x in lines if x["id"] == lid)
            assert sh["t0"] - lead[sh["id"]] - 1e-6 <= l["t0"] < sh["t1"]


def test_min_dur_enforced():
    ep = Episode(EP)
    tl = build_timeline(ep.script, ep.storyboard, fake_tts(ep.script, dur=0.5), 30)
    for sh, sp in zip(ep.storyboard.shots, tl["shots"]):
        if sh.min_dur and sh.lines:
            assert sp["t1"] - sp["t0"] >= sh.min_dur - 0.05


def test_changing_one_line_only_moves_later_shots():
    ep = Episode(EP)
    t1 = fake_tts(ep.script)
    t2 = json.loads(json.dumps(t1)); t2["l07"]["dur"] += 3.0   # large enough to exceed s04's min_dur
    a = build_timeline(ep.script, ep.storyboard, t1, 30)["shots"]
    b = build_timeline(ep.script, ep.storyboard, t2, 30)["shots"]
    changed_len = [x["id"] for x, y in zip(a, b) if x["frames"] != y["frames"]]
    assert changed_len == ["s04"]                       # only the shot containing l07 changes length


def test_time_expressions():
    tl = dict(lines=[dict(id="l1", text="冰面很滑", t0=10.0, t1=12.0)], words={"l1": [dict(w="冰面", t0=10.5, t1=10.9)]})
    shot = dict(t0=9.0, t1=14.0)
    assert resolve("line:l1", shot, tl) == pytest.approx(1.0)
    assert resolve("line_end:l1", shot, tl) == pytest.approx(3.0)
    assert resolve("word:l1:冰面", shot, tl) == pytest.approx(1.5)
    assert resolve(-0.5, shot, tl) == pytest.approx(4.5)
    assert resolve("+0.6", shot, tl, start=1.0) == pytest.approx(1.6)


def test_lint_rejects_banned_punctuation():
    with pytest.raises(ValueError):
        Line(id="x", text="这是一句话，带逗号")


def test_lint_clean_on_episode():
    assert not [i for i in lint_script(Episode(EP)) if i["level"] == "error"]


def test_continuous_camera_inherits_previous_end():
    ep = Episode(EP)
    cams = resolve_cameras(ep.storyboard.shots)
    ids = [s.id for s in ep.storyboard.shots]
    i = ids.index("s04")
    assert cams[i]["start"] == cams[i - 1]["end"]


def test_kit_signature_is_granular():
    a = kit_signature("room", ["peg_doll", "ice_block", "glow_bar"])
    b = kit_signature("room", ["peg_doll", "ice_block"])
    c = kit_signature("dark_desk", ["panel"])
    assert len({a, b, c}) == 3
    assert a == kit_signature("room", ["peg_doll", "ice_block", "glow_bar"])


def test_one_line_edit_changes_only_its_shot_render_key():
    """Regression for the phase-3 finding: with float timing, editing l07 changed 5 shots' cache keys
    (sub-frame drift). With frame-quantised timing only the shot containing l07 may change."""
    from kepu.cache import Ledger
    from kepu.overlays import OverlayRenderer
    from kepu.render3d import load_style, shot_job
    ep = Episode(EP)
    style = load_style(ep.brief.style_preset)
    real = {}
    for l in ep.script.all_lines():
        m = json.loads(next((EP / "03_tts").glob(f"{l.id}_*.json")).read_text(encoding="utf-8"))
        real[l.id] = dict(dur=m["dur"], words=m["words"], wav="x.wav", key="k")
    edited = json.loads(json.dumps(real)); edited["l07"]["dur"] += 2.5   # exceeds s04's min_dur, so s04 really changes
    for w in edited["l07"]["words"]:
        w["t1"] += 0.03
    ov = OverlayRenderer(EP / ".cache" / "overlays", Ledger())
    try:
        keys = []
        for tts in (real, edited):
            tl = build_timeline(ep.script, ep.storyboard, tts, 30)
            spans = {s["id"]: s for s in tl["shots"]}
            keys.append({sh.id: shot_job(sh, cam, spans[sh.id], tl, style, "final", ov)[1]
                         for sh, cam in zip(ep.storyboard.shots, resolve_cameras(ep.storyboard.shots))})
    finally:
        ov.close()
    changed = [k for k in keys[0] if keys[0][k] != keys[1][k]]
    assert changed == ["s04"], changed


def test_overlay_keepout_flags_overlap_only_while_both_visible():
    from kepu.qa import overlay_keepout
    spans = [dict(id="s1", t0=10.0, t1=12.0)]
    box_far, box_hit = [1200, 300, 1700, 800], [500, 100, 900, 500]
    keep = {"s1": {"gauge": [box_far] * 30 + [box_hit] * 30}}          # object drifts under the overlay at t=11 s
    early = [dict(tpl="readout", t0=10.0, t1=10.9, box=[130, 110, 600, 260], shot="s1")]
    late = [dict(tpl="readout", t0=11.2, t1=12.0, box=[130, 110, 600, 260], shot="s1")]
    chrome = [dict(tpl="subtitle", t0=10.0, t1=12.0, box=[500, 950, 900, 60], shot=None)]
    assert overlay_keepout(early + chrome, keep, spans, 30) == []
    hits = overlay_keepout(late, keep, spans, 30)
    assert len(hits) == 1 and hits[0]["obj"] == "gauge" and hits[0]["overlap"] > 0.02


def test_subtitles_touch_but_never_overlap_with_frame_gaps():
    from kepu.compose import subtitle_windows
    fps = 30
    lines = [dict(t0=f0 / fps, t1=f1 / fps) for f0, f1 in [(10, 70), (74, 130), (134, 200), (214, 260)]]   # 4-frame gaps (0.133 s)
    w = subtitle_windows(lines)
    for (a0, a1), (b0, b1) in zip(w, w[1:]):
        assert a1 <= b0 + 1e-9 and a0 < a1


def test_leader_line_stops_at_object_box():
    from kepu.compose import leader_end
    box = [840, 85, 1275, 503]                         # Faraday's head on screen
    x, y = leader_end(1310, 346, 1050, 294, box, inset=14)
    assert 1255 <= x <= 1275 and 290 < y < 346         # ends just inside the head's right edge, not at its centre
    assert leader_end(1000, 300, 1050, 294, box) == (1050, 294)   # label edge inside the box: unchanged


def test_canonical_window_ignores_what_happens_outside_the_shot():
    from kepu.segment import canonical_window
    # a logo that faded in 40 s before the shot looks identical to one that faded in 41 s before
    assert canonical_window(-40.0, 999.0, 0.5, 0.4, 90, 30) == canonical_window(-41.0, 500.0, 0.5, 0.4, 90, 30)
    assert canonical_window(1.0, 2.0, 0.2, 0.2, 90, 30) == (1.0, 2.0)          # inside: unchanged
    assert canonical_window(3.5, 4.0, 0.2, 0.2, 90, 30) is None                 # starts after the last frame
    assert canonical_window(-2.0, 0.0, 0.2, 0.2, 90, 30) is None                # ended at the first frame


def test_one_line_edit_changes_only_its_shot_segment_key():
    """P0-4: compositing is cached per shot; editing l07 must only re-composite the shot that contains it."""
    from kepu.cache import Ledger
    from kepu.compose import plan_compose
    from kepu.overlays import OverlayRenderer
    from kepu.render3d import load_style, shot_job
    ep = Episode(EP)
    style = load_style(ep.brief.style_preset)
    real = {}
    for l in ep.script.all_lines():
        m = json.loads(next((EP / "03_tts").glob(f"{l.id}_*.json")).read_text(encoding="utf-8"))
        real[l.id] = dict(dur=m["dur"], words=m["words"], wav="x.wav", key="k")
    edited = json.loads(json.dumps(real)); edited["l07"]["dur"] += 2.5
    for w in edited["l07"]["words"]:
        w["t1"] += 0.03
    ov = OverlayRenderer(EP / ".cache" / "overlays", Ledger())
    try:
        keys = []
        for tts in (real, edited):
            tl = build_timeline(ep.script, ep.storyboard, tts, 30)
            spans = {s["id"]: s for s in tl["shots"]}
            dirs = {sh.id: f"render/final/{sh.id}_{shot_job(sh, cam, spans[sh.id], tl, style, 'final', ov)[1]}"
                    for sh, cam in zip(ep.storyboard.shots, resolve_cameras(ep.storyboard.shots))}
            plan = plan_compose(ep, tl, dirs, style, ov, "final", 1920, 1080)
            keys.append({job["shot"]: key for job, key in plan["jobs"]})
    finally:
        ov.close()
    changed = [k for k in keys[0] if keys[0][k] != keys[1][k]]
    # s04 contains l07; s05 may change only because s04's source credit is allowed to run on into it
    assert changed[:1] == ["s04"] and set(changed) <= {"s04", "s05"}, changed
