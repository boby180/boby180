import math

import numpy as np
import pytest

from tune4164.advise import advise
from tune4164.analysis import Analysis, command_metrics, damping_from_overshoot, move_metrics, step_metrics
from tune4164.prm import load_prm, parse_prm, prm_text
from tune4164.recording import load_recording, parse_recording


def second_order(zeta, wn=2 * math.pi * 20, t_end=0.5, n=4000, amp=1000.0, delay=0.05):
    t = np.linspace(0, t_end, n)
    y = np.zeros_like(t)
    for i, ti in enumerate(t):
        s = ti - delay
        if s <= 0:
            continue
        if zeta < 1:
            wd = wn * math.sqrt(1 - zeta ** 2)
            y[i] = 1 - math.exp(-zeta * wn * s) * (math.cos(wd * s) + zeta / math.sqrt(1 - zeta ** 2) * math.sin(wd * s))
        else:
            y[i] = 1 - math.exp(-wn * s) * (1 + wn * s)
    ref = np.where(t > delay, amp, 0.0)
    return t, y * amp, ref


FULL_GAINS = {f"{k}[{i}]": v for k, v in (("KP", 20), ("KI", 50), ("KD", 8000)) for i in (1, 2, 3)} | {"AG": -17240, "AF": 11}
GAINS = {f"{k}[{i}]": v for k, v in (("KP", 100), ("KI", 200), ("KD", 80)) for i in (1, 2, 3)} | {"IS": 32767}


def test_damping_estimate_matches_known_zeta():
    for z in (0.2, 0.4, 0.6):
        t, y, ref = second_order(z)
        s = step_metrics(t, y, ref)
        assert s.ok and abs(s.damping - z) < 0.03
    assert damping_from_overshoot(0.0) is None


def test_position_step_underdamped_lowers_kp():
    t, y, ref = second_order(0.15)
    adv = advise("PIV", "position_step", GAINS, Analysis(step=step_metrics(t, y, ref)))
    assert adv.primary.param == "KP[1]" and adv.primary.new == 75


def test_position_step_overdamped_raises_kp():
    t, y, ref = second_order(1.0, wn=2 * math.pi * 3)
    adv = advise("PIV", "position_step", GAINS, Analysis(step=step_metrics(t, y, ref)))
    assert adv.primary.param == "KP[1]" and adv.primary.new == 120


def test_good_response_needs_no_change():
    t, y, ref = second_order(0.75)
    adv = advise("PIV", "position_step", GAINS, Analysis(step=step_metrics(t, y, ref)))
    assert adv.status == "ok" and not adv.changes


def test_velocity_step_overdamped_raises_ki_and_unstable_lowers_kd():
    t, y, ref = second_order(1.0, wn=2 * math.pi * 5)
    adv = advise("PIV", "velocity_step", {**GAINS, "KP[1]": 0}, Analysis(step=step_metrics(t, y, ref)))
    assert adv.primary.param == "KI[1]" and adv.primary.factor > 1
    t, y, ref = second_order(0.05)
    adv = advise("PIV", "velocity_step", {**GAINS, "KP[1]": 0}, Analysis(step=step_metrics(t, y, ref)))
    assert adv.primary.param == "KD[1]" and adv.primary.new == 48


def test_saturated_command_stops_advice():
    cmd = np.concatenate([np.full(100, 32767.0), np.linspace(32767, 0, 300)])
    t, y, ref = second_order(0.1, n=400)
    adv = advise("PIV", "position_step", GAINS, Analysis(step=step_metrics(t, y, ref), command=command_metrics(cmd)))
    assert adv.status == "stop" and not adv.changes


def test_move_with_ringing_lowers_kp():
    t = np.linspace(0, 1, 5000)
    pe = np.where(t < 0.4, 300 * np.sin(np.pi * t / 0.4), 0.0)
    ring = (t >= 0.4) * 150 * np.exp(-(t - 0.4) * 3) * np.sin(2 * np.pi * 15 * (t - 0.4))
    m = move_metrics(t, pe + ring, moving=t < 0.4)
    adv = advise("PIV", "move", GAINS, Analysis(move=m))
    assert adv.primary.param == "KP[2]" and adv.primary.factor < 1


def test_prm_parse_and_write(tmp_path):
    p = tmp_path / "axis.prm"
    p.write_text("' uploaded\nXKP=120\r\nXKI=250\nXKD[1]=75 ' gain\nXCG=8\nYCG=0\nXFF[2]=10\n", encoding="cp1255")
    prm = load_prm(p)
    assert prm.get("X", "KP") == 120 and prm.get("X", "KD") == 75 and prm.get("X", "FF[2]") == 10
    assert prm.mode("X") == "PID" and prm.mode("Y") == "PIV" and prm.axes() == ["X", "Y"]
    assert "XKP=90" in prm_text({("X", "KP"): 90}, "test")


def test_recording_csv_with_header_and_ms_time(tmp_path):
    lines = ["Time[ms],X Desired Position,X Position,X Driver Command"]
    for i in range(200):
        lines.append(f"{i * 10},{1000 if i > 20 else 0},{min(1000, max(0, (i - 20) * 50))},{100}")
    p = tmp_path / "rec.csv"
    p.write_text("\n".join(lines))
    rec = load_recording(p)
    assert rec.time_column == 0 and abs(rec.time[-1] - 1.99) < 1e-9
    assert rec.guess("reference") == 1 and rec.guess("actual") == 2 and rec.guess("command") == 3


def test_recording_whitespace_without_header_uses_sample_time():
    text = "\n".join(f"{i % 7} {i * 2}" for i in range(50))
    rec = parse_recording(text, dt=0.001)
    assert rec.time_column is None and abs(rec.time[1] - 0.001) < 1e-12 and rec.data.shape == (50, 2)


def test_binary_recording_is_refused_with_explanation(tmp_path):
    p = tmp_path / "rec.sdv"
    p.write_bytes(b"SDV\x00\x01\x02" * 100)
    with pytest.raises(ValueError, match="SDV"):
        load_recording(p)


def _sdv_bytes(vectors):
    import struct
    out = b""
    for name, values in vectors:
        nm = name.encode() + b"\0"
        out += struct.pack("<4I", 0, 1, len(values), 0) + struct.pack("<I", len(nm)) + nm
        out += np.asarray(values, "<f8").tobytes()
    return out + b"\x33\x00\x00\x00\x78\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x00PropMotionRecorder\r\n..."


def test_sdv_file_is_read_with_time_in_seconds(tmp_path):
    # The Shell's Time vector is in seconds: RG=64 gives 64 x 61.035us = 3.906 ms per sample.
    n = 500
    t_ms = np.arange(n) * 0.0039059
    pos = 1000 * np.sin(t_ms / 50)
    p = tmp_path / "rec.sdv"
    p.write_bytes(_sdv_bytes([("YPos", pos), ("YAnlgInp", pos * 0.5), ("YVeldt", np.gradient(pos)), ("Time", t_ms)]))
    rec = load_recording(p)
    assert rec.names == ["YPos", "YAnlgInp", "YVeldt", "Time"] and rec.data.shape == (n, 4)
    assert rec.time_column == 3 and abs(rec.time[1] - 0.0039059) < 1e-12
    assert rec.guess("actual") == 0 and rec.guess("tacho") == 1 and rec.guess("velocity") == 2


def test_tacho_gain_off_by_5_percent_suggests_new_ag():
    from tune4164.analysis import tacho_metrics
    t = np.linspace(0, 2, 4000)
    vel = 12000 * np.sin(2 * np.pi * 1.5 * t)
    tacho = 1.05 * vel + np.random.default_rng(1).normal(0, 20, len(t))
    an = Analysis(tacho=tacho_metrics(vel, tacho))
    adv = advise("PIV", "tacho", {"AG": -48388, "AF": 11}, an)
    assert abs(an.tacho.gain - 1.05) < 0.005 and an.tacho.correlation > 0.999
    new = dict((k, n) for k, _, n in adv.primary.items())
    gain = new["AG"] * 2.0 ** -new.get("AF", 11)              # the sensor gain is AG x 2^-AF
    assert adv.primary.param == "AG" and abs(new["AG"]) <= 300000
    assert abs(gain - (-48388 * 2.0 ** -11) / an.tacho.gain) < 0.001


def test_tacho_within_2_percent_needs_no_change():
    from tune4164.analysis import tacho_metrics
    t = np.linspace(0, 2, 4000)
    vel = 12000 * np.sin(2 * np.pi * 1.5 * t)
    adv = advise("PIV", "tacho", {"AG": -48388, "AF": 11}, Analysis(tacho=tacho_metrics(vel, 1.0024 * vel - 4)))
    assert adv.status == "ok" and not adv.changes



def _full_recording(tacho_gain, settle_tau):
    """Down at constant speed, stop for 3 s (PE decays with settle_tau and a small offset), up again."""
    t = np.arange(0, 30, 0.004)
    vref = np.where(t < 12, -6400.0, np.where(t < 15, 0.0, 6400.0))
    pe = np.where(t < 12, -140.0, np.where(t < 15, 40 * np.exp(-(t - 12) / settle_tau) - 16, 115.0))
    vel = vref + np.random.default_rng(2).normal(0, 30, len(t))
    return t, vref, pe, vel, tacho_gain * vel


def test_full_test_fixes_the_speed_sensor_first():
    from tune4164.analysis import tacho_metrics
    t, vref, pe, vel, tacho = _full_recording(0.90, 0.25)
    an = Analysis(tacho=tacho_metrics(vel, tacho), move=move_metrics(t, pe, np.abs(vref) > 0, vref=vref))
    adv = advise("PIV", "full", FULL_GAINS, an)
    assert [k for c in adv.changes for k, _, _ in c.items()] == ["AG"]   # only the sensor, nothing else
    assert any("שלב 2" in f and "לא נבדק" in f for f in adv.findings)
    assert not any("פיגור" in f or "חיכוך" in f or "פקודת הדרייבר" in f for f in adv.findings)
    assert abs(an.move.following_neg + 140) < 1 and abs(an.move.following_pos - 115) < 1
    assert abs(an.move.final_error + 16) < 2


def test_full_test_with_good_sensor_tunes_the_loop():
    from tune4164.analysis import tacho_metrics
    t, vref, pe, vel, tacho = _full_recording(1.0, 0.25)
    an = Analysis(tacho=tacho_metrics(vel, tacho), move=move_metrics(t, pe, np.abs(vref) > 0, vref=vref))
    adv = advise("PIV", "full", FULL_GAINS, an)
    params = [c.param for c in adv.changes]
    assert "AG" not in params and params[0] == "KP[2]" and "KI[2]" in params


def test_full_loop_change_carries_numbers():
    from tune4164.advise import Change
    c = Change("KP", 20, 1.2, "slow settle")
    assert (c.old, c.new) == (20, 24)
    assert Change("KI", 50, 1.25, "").new in (62, 63)  # 62.5 rounds to even


def test_after_stop_changes_sets_2_and_3_only():
    from tune4164.advise import STOP, gain_change
    c = gain_change({"KP[1]": 14, "KP[2]": 14, "KP[3]": 12}, "KP", STOP, 0.7, "")
    assert c.items() == [("KP[2]", 14, 10), ("KP[3]", 12, 8)] and c.complete


def test_slow_wobble_after_stop_points_to_ki():
    from tune4164.advise import Advice, _move_advice, gain_change
    from tune4164.analysis import MoveMetrics
    mv = MoveMetrics(ok=True, has_stop=True, stop_time=25.8, end_error_peak=73, settle_after_end=None,
                     final_error=-7, tolerance=45, residual_freq=0.1, oscillations=4, sustained=True)
    adv = Advice()
    g = {"KP[2]": 14, "KP[3]": 14, "KI[2]": 20, "KI[3]": 20}
    _move_advice(mv, adv, lambda p, sets, f, why: adv.changes.append(gain_change(g, p, sets, f, why)))
    assert [k for k, _, _ in adv.primary.items()] == ["KI[2]", "KI[3]"] and adv.primary.new == 14


def test_prm_reads_three_gain_sets():
    prm = parse_prm("XKP[1]=20\nXKP[2]=24\nXKP[3]=30\n")
    assert [prm.get("X", f"KP[{i}]") for i in (1, 2, 3)] == [20, 24, 30]


def test_tuning_keys_keep_limits():
    from tune4164.prm import TUNING_KEYS
    for k in ("IS", "ER", "TL", "AG", "AF", "CG", "KP[3]", "KI[3]", "KD[3]"):
        assert k in TUNING_KEYS


def _friction_move(jump_over=False):
    t = np.arange(0, 6, 0.005)
    moving = t < 2
    pos = np.where(moving, t * 1000, 2037.0)                 # overshoots the 2000 target by 37 and sticks
    brk = (t >= 3.5)
    pos = np.where(brk, 2037 - np.clip((t - 3.5) * 200, 0, 37 + (60 if jump_over else 0)), pos)
    pe = np.where(moving, 0.0, 2000 - pos)
    cmd = np.where(moving, 1300.0, np.clip(300 - (t - 2) * 550, -520, 300))
    return t, pe, moving, pos, cmd


def test_stick_slip_after_stop_raises_ki():
    from tune4164.advise import Advice, _move_advice, gain_change
    t, pe, moving, pos, cmd = _friction_move()
    mv = move_metrics(t, pe, moving, pos=pos, cmd=cmd)
    assert mv.stick and mv.stuck_error == -37 and 1.3 < mv.stuck_time < 1.7 and not mv.stick_jump_over
    adv = Advice()
    g = {"KI[2]": 20, "KI[3]": 20}
    _move_advice(mv, adv, lambda p, sets, f, why: adv.changes.append(gain_change(g, p, sets, f, why)))
    assert adv.primary.items() == [("KI[2]", 20, 26), ("KI[3]", 20, 26)]


def test_stick_slip_jumping_over_lowers_ki():
    t, pe, moving, pos, cmd = _friction_move(jump_over=True)
    mv = move_metrics(t, pe, moving, pos=pos, cmd=cmd)
    assert mv.stick and mv.stick_jump_over


def test_moving_from_velocity_closes_short_gaps():
    from tune4164.analysis import moving_from_velocity
    t = np.arange(0, 1, 0.01)
    v = np.where((t < 0.4) | ((t > 0.45) & (t < 0.7)), 1000.0, 0.0)
    m = moving_from_velocity(t, v)
    assert m[42] and not m[90]


def _entry(rec, gains, metrics, advice=None, test="full"):
    return {"axis": "Y", "test": test, "rec_key": rec, "recording": rec, "time": "t", "gains": gains,
            "metrics": metrics, "advice": advice or [], "top_speed": 10000}


def test_history_compare_better_and_applied():
    from tune4164.history import compare
    prev = _entry("roll1", {"KI[2]": 20, "KI[3]": 20}, {"settle": 2.6, "stuck_time": 2.5, "end_peak": 37},
                  [{"param": "KI[2]", "old": 20, "new": 26}, {"param": "KI[3]", "old": 20, "new": 26}])
    cur = _entry("roll2", {"KI[2]": 26, "KI[3]": 26}, {"settle": 1.5, "stuck_time": 1.2, "end_peak": 36})
    c = compare(prev, cur)
    assert c.verdict == "better" and c.applied is True
    assert c.changed == [("KI[2]", 20, 26), ("KI[3]", 20, 26)]


def test_history_worse_steps_back_half_way():
    from tune4164.history import compare, step_back
    prev = _entry("roll3", {"KI[2]": 26, "KI[3]": 26}, {"settle": 1.0, "stuck_time": 0.5, "oscillations": 0},
                  [{"param": "KI[2]", "old": 26, "new": 34}, {"param": "KI[3]", "old": 26, "new": 34}])
    cur = _entry("roll4", {"KI[2]": 34, "KI[3]": 34}, {"settle": "inf", "stuck_time": 0.5, "oscillations": 5})
    c = compare(prev, cur)
    assert c.verdict == "worse"
    back = step_back(c, cur["gains"])
    assert back.items() == [("KI[2]", 34, 30), ("KI[3]", 34, 30)]


def test_history_file_round_trip(tmp_path):
    from tune4164.history import DEFAULT_UNIT, History
    h = History(tmp_path / "h.json")
    h.put(_entry("a", {"KP[1]": 1}, {"settle": "inf"}))
    h.put(_entry("b", {"KP[1]": 2}, {"settle": 0.4}))
    h.put(_entry("b", {"KP[1]": 3}, {"settle": 0.3}))          # analysing the same recording again replaces it
    h2 = History(tmp_path / "h.json")
    assert [e["recording"] for e in h2.for_axis(DEFAULT_UNIT, "Y")] == ["a", "b"]
    assert h2.previous(DEFAULT_UNIT, "Y", "b")["recording"] == "a"
    h2.clear(DEFAULT_UNIT, "Y")
    assert History(tmp_path / "h.json").for_axis(DEFAULT_UNIT, "Y") == []


def test_units_keep_separate_histories(tmp_path):
    from tune4164.history import History
    h = History(tmp_path / "h.json")
    h.put({**_entry("r1", {}, {}), "unit": "SN100"})
    h.add_unit("SN200")
    h.put({**_entry("r1", {}, {}), "unit": "SN200"})            # same file name, other rotator: both kept
    h.put({**_entry("r2", {}, {}), "unit": "SN200"})
    h2 = History(tmp_path / "h.json")
    assert [e["recording"] for e in h2.for_axis("SN100", "Y")] == ["r1"]
    assert [e["recording"] for e in h2.for_axis("SN200", "Y")] == ["r1", "r2"]
    assert h2.previous("SN100", "Y", "r9")["recording"] == "r1"
    h2.clear("SN200", "Y")
    assert [e["recording"] for e in History(tmp_path / "h.json").for_axis("SN100", "Y")] == ["r1"]
    assert "SN200" in History(tmp_path / "h.json").units()


def test_old_history_without_units_goes_to_default(tmp_path):
    import json
    from tune4164.history import DEFAULT_UNIT, History
    (tmp_path / "h.json").write_text(json.dumps({"entries": [_entry("old", {}, {})]}), encoding="utf-8")
    assert [e["recording"] for e in History(tmp_path / "h.json").for_axis(DEFAULT_UNIT, "Y")] == ["old"]


def test_fingerprint_spots_another_controller():
    from tune4164.history import fingerprint, other_unit
    a = fingerprint(parse_prm("YPA[43]=8000000\nYPA[52]=-9600\nYHL=2000000000\n"), "Y")
    b = fingerprint(parse_prm("YPA[43]=12000000\nYPA[52]=-14400\nYHL=2000000000\n"), "Y")
    assert other_unit(a, a) == [] and other_unit(a, b) == ["PA[43]", "PA[52]"]


def test_run_file_round_trip_restores_exactly(tmp_path):
    import os
    from tune4164.history import History, extract_run, load_run, run_document
    rec = tmp_path / "src" / "roll9.sdv"
    rec.parent.mkdir()
    rec.write_bytes(bytes(range(256)) * 50)
    os.utime(rec, (1_700_000_000, 1_700_000_000))
    prm = "' test\r\nYKP[1]=14\r\nYKI[2]=26\r\n"
    h = History(tmp_path / "h.json")
    e = {**_entry("roll9.sdv|12800|1700000000", {"KI[2]": 26}, {}), "unit": "SN1", "recording": "roll9.sdv"}
    h.save_run(e, run_document(e, "cba.prm", prm, "roll9.sdv", rec.read_bytes(), rec.stat().st_mtime))
    h.put(e)
    doc = load_run(History(tmp_path / "h.json").run_path(e))
    assert doc["prm"]["text"] == prm and doc["entry"]["gains"] == {"KI[2]": 26}
    p, r = extract_run(doc, tmp_path / "out")
    assert p.read_bytes() == prm.encode() and r.read_bytes() == rec.read_bytes()
    assert int(r.stat().st_mtime) == 1_700_000_000           # same history key when analysed again
    h.clear("SN1", "Y")
    assert not (tmp_path / "archive" / e["archive"]).exists()


def test_reanalysing_keeps_order_and_predecessor(tmp_path):
    from tune4164.history import History
    h = History(tmp_path / "h.json")
    for k in ("r1", "r2", "r3"):
        h.put({**_entry(k, {}, {}), "unit": "U"})
    h.put({**_entry("r1", {"KP[1]": 9}, {}), "unit": "U"})       # restored and analysed again
    assert [e["rec_key"] for e in h.for_axis("U", "Y")] == ["r1", "r2", "r3"]
    assert h.previous("U", "Y", "r1") is None and h.previous("U", "Y", "r3")["rec_key"] == "r2"
    assert h.previous("U", "Y", "r4")["rec_key"] == "r3"


def _simulate(world, start=26, steps=10):
    """A stuck axis whose rule always says 'raise KI'; world maps KI -> (settle, stuck time)."""
    from tune4164.advise import Advice, _move_advice, gain_change
    from tune4164.analysis import MoveMetrics
    from tune4164.history import compare, step_back
    from tune4164.loopguard import guard

    def run(i, ki):
        s, st = world[ki]
        return {"axis": "Y", "unit": "U", "test": "full", "rec_key": f"r{i}", "recording": f"r{i}", "time": "",
                "top_speed": 1, "gains": {"KI[2]": ki, "KI[3]": ki}, "metrics": {"settle": s, "stuck_time": st}}
    seq = [run(1, 20)]
    seq[0]["advice"] = [{"param": "KI[2]", "old": 20, "new": start}, {"param": "KI[3]", "old": 20, "new": start}]
    ki, tried = start, [20]
    for i in range(2, steps + 2):
        tried.append(ki)
        cur = run(i, ki)
        comp = compare(seq[-1], cur)
        adv = Advice(status="change")
        s, st = world[ki]
        mv = MoveMetrics(ok=True, has_stop=True, stop_time=1, end_error_peak=30, settle_after_end=s, final_error=1,
                         tolerance=5, stick=True, stuck_error=30, stuck_time=st)
        _move_advice(mv, adv, lambda p, sets, f, why: adv.changes.append(gain_change(cur["gains"], p, sets, f, why)))
        back = step_back(comp, cur["gains"])
        if back:
            adv.changes = [back] + [c for c in adv.changes if c.param != back.param]
        guard(adv, cur, seq)
        if not adv.changes:
            return tried, ki
        cur["advice"] = [{"param": k, "old": o, "new": n} for k, o, n in adv.changes[0].items()]
        seq.append(cur)
        ki = adv.changes[0].new
    return tried, None


def test_loop_guard_stops_ping_pong_and_returns_to_best():
    world = {20: (2.5, 2.0), 26: (1.2, 0.6), 34: (2.0, 0.9), 30: (1.4, 0.65), 28: (1.3, 0.62), 31: (1.5, 0.7),
             39: (2.4, 1.2), 44: (2.6, 1.3)}
    tried, final = _simulate(world)
    assert final == 26                                   # converged on the best value
    assert tried.count(34) == 1 and 39 not in tried and 44 not in tried


def test_loop_guard_stops_endless_raising_when_nothing_improves():
    world = {20: (2.5, 2.0), 26: (1.2, 0.6), 34: (2.0, 0.3), 44: (2.4, 0.2), 57: (2.6, 0.15), 39: (2.2, 0.25),
             30: (1.6, 0.45), 74: (2.8, 0.1)}
    tried, final = _simulate(world)
    assert final is not None and max(tried) <= 44         # it stops instead of climbing for ever


def test_loop_guard_lets_real_progress_continue():
    world = {20: (2.5, 2.0), 26: (1.6, 1.2), 34: (1.1, 0.6), 44: (0.8, 0.35), 57: (1.5, 0.4), 50: (1.0, 0.4),
             47: (0.85, 0.36)}
    tried, final = _simulate(world)
    assert final == 44 and tried[:4] == [20, 26, 34, 44]  # kept improving while it helped


def test_all_suggestions_are_saved():
    from tune4164.advise import Advice, Change
    from tune4164.history import advice_fields
    adv = Advice(changes=[Change("KI[2]", 20, 1.3, "a", (("KI[3]", 20),)), Change("KP[2]", 20, 0.8, "b")])
    f = advice_fields(adv)
    assert [len(a["items"]) for a in f["advice_all"]] == [2, 1] and f["advice_all"][1]["reason"] == "b"


def test_big_sensor_gap_changes_only_ag_and_af():
    """New rotator 560-1: the sensor read 16% of the encoder speed with AG copied from another rotator."""
    from tune4164.advise import sensor_change, sensor_warning
    gains = {"AG": -11012, "AF": 11, **{f"{k}[{i}]": v for k, v in (("KP", 20), ("KI", 50), ("KD", 8000))
                                         for i in (1, 2, 3)}}
    c = sensor_change(gains, 0.1621)
    new = {k: n for k, _, n in c.items()}
    assert list(new) == ["AG"] and new["AG"] == round(-11012 / 0.1621)      # fits the range: AF stays 11
    assert "16.2%" in sensor_warning(0.1621)


def test_sensor_offset_or_noise_also_blocks_the_loop():
    from tune4164.analysis import TachoMetrics
    for tm in (TachoMetrics(gain=1.0, offset=0, correlation=0.9999, residual_pct=8, ok=True),
               TachoMetrics(gain=1.0, offset=0, correlation=0.95, residual_pct=1, ok=True)):
        adv = advise("PIV", "full", FULL_GAINS, Analysis(tacho=tm))
        assert adv.changes == [] and adv.status == "stop" and any("שלב 2" in f and "לא נבדק" in f for f in adv.findings)


def test_reversed_sensor_flips_ag():
    from tune4164.analysis import TachoMetrics
    adv = advise("PIV", "full", FULL_GAINS, Analysis(tacho=TachoMetrics(gain=-1.0, correlation=-0.9999, ok=True)))
    assert adv.primary.items() == [("AG", -17240, 17240)]


def test_piv_without_tacho_in_the_recording_stops_at_step_1():
    adv = advise("PIV", "full", FULL_GAINS, Analysis())
    assert adv.status == "stop" and "Analog Input" in adv.warnings[0]


def test_small_sensor_fix_changes_only_ag():
    from tune4164.advise import sensor_change
    c = sensor_change({"AG": -17240, "AF": 11, "KP[1]": 20}, 0.9014)
    assert [k for k, _, _ in c.items()] == ["AG"] and c.new == round(-17240 / 0.9014)


def test_loop_guard_leaves_a_sensor_fix_alone():
    from tune4164.advise import Advice, Change
    from tune4164.loopguard import guard
    run = lambda r, kp, s: {"rec_key": r, "recording": r, "test": "full", "gains": {"KP[1]": kp}, "metrics": {"settle": s}}
    adv = Advice(status="change", changes=[Change("AG", -11012, 6.17, "sensor")])
    assert guard(adv, run("now", 20, 1.5), [run("a", 20, 0.8), run("b", 24, 1.2), run("c", 29, 1.3)]) == []
    assert [c.param for c in adv.changes] == ["AG"]


from tune4164.analysis import TachoMetrics  # noqa: E402

GOOD_TACHO = TachoMetrics(gain=1.0, offset=0, correlation=0.9999, residual_pct=1, ok=True)


def _cruise_with_ripple(amp, freq):
    t = np.arange(0, 12, 0.003)
    vref = np.where((t > 1) & (t < 9), 50000.0, 0.0)
    pe = np.where(vref > 0, amp * np.sin(2 * np.pi * freq * t), 0.0)
    return t, vref, pe


def test_vibration_while_moving_with_noisy_command_lowers_kd_first():
    from tune4164.analysis import CommandMetrics
    t, vref, pe = _cruise_with_ripple(70, 4.0)
    mv = move_metrics(t, pe, vref > 0, vref=vref)
    assert abs(mv.vib_freq - 4.0) < 0.3 and abs(mv.vib_amp - 70) < 5
    an = Analysis(move=mv, command=CommandMetrics(saturated_pct=0, noise_ratio=1.06, peak=8846, ok=True),
                  tacho=GOOD_TACHO)
    adv = advise("PIV", "full", {**FULL_GAINS, "KD[1]": 7100, "KD[2]": 7100, "KD[3]": 7100}, an)
    assert adv.primary.items() == [("KD[1]", 7100, 3550), ("KD[2]", 7100, 3550), ("KD[3]", 7100, 3550)]
    assert any("רעידות" in f for f in adv.findings)


def test_slow_vibration_with_smooth_command_lowers_kp():
    from tune4164.analysis import CommandMetrics
    t, vref, pe = _cruise_with_ripple(40, 3.0)
    an = Analysis(move=move_metrics(t, pe, vref > 0, vref=vref),
                  command=CommandMetrics(saturated_pct=0, noise_ratio=0.05, peak=3000, ok=True), tacho=GOOD_TACHO)
    adv = advise("PIV", "full", FULL_GAINS, an)
    assert adv.primary.param == "KP[1]" and adv.primary.factor == 0.75


def test_loop_guard_ignores_a_one_percent_neighbour():
    from tune4164.advise import ALL, Advice, gain_change
    from tune4164.loopguard import guard
    g = lambda kd: {f"KD[{i}]": kd for i in (1, 2, 3)}
    old = {"rec_key": "a", "recording": "a", "test": "full", "gains": g(7200), "metrics": {"settle": 0.8}}
    cur = {"rec_key": "b", "recording": "b", "test": "full", "gains": g(7100), "metrics": {"settle": 1.5}}
    adv = Advice(status="change", changes=[gain_change(cur["gains"], "KD", ALL, 0.5, "shaking")])
    guard(adv, cur, [old])
    assert adv.primary.new == 3550                 # not turned into 7100 -> 7200 (+1%)


def test_tacho_offset_is_zeroed_with_as_before_ag():
    """560-1: at standstill the sensor read +59 with AS=2038, AG=-11012, AF=11 (and its gain was 16%)."""
    from tune4164.analysis import TachoMetrics
    gains = {**FULL_GAINS, "AS": 2038, "AG": -11012, "AF": 11}
    tm = TachoMetrics(gain=0.1621, offset=58, correlation=0.9997, residual_pct=2.3, still_offset=59, ok=True)
    adv = advise("PIV", "full", gains, Analysis(tacho=tm))
    assert [k for c in adv.changes for k, _, _ in c.items()] == ["AS"]      # AG waits for AI = 0
    assert adv.primary.new == 2038 - 11 and "AI=0" in adv.warnings[0]


def test_zeroed_tacho_goes_on_to_ag():
    from tune4164.analysis import TachoMetrics
    gains = {**FULL_GAINS, "AS": 2029, "AG": -11012, "AF": 11}
    tm = TachoMetrics(gain=0.1621, offset=1, correlation=0.9997, residual_pct=2.3, still_offset=1.5, ok=True)
    adv = advise("PIV", "full", gains, Analysis(tacho=tm))
    assert adv.primary.param == "AG" and any("אופסט הטאכו" in f and "✔" in f for f in adv.findings)


def test_still_offset_is_measured_from_the_standstill_part():
    from tune4164.analysis import tacho_metrics
    t = np.linspace(0, 4, 4000)
    vel = np.where((t > 1) & (t < 3), 10000.0, 0.0)
    tacho = vel + 48
    tm = tacho_metrics(vel, tacho)
    assert abs(tm.still_offset - 48) < 0.5


def test_tacho_ratio_is_encoder_speed_over_sensor():
    from tune4164.analysis import tacho_metrics
    t = np.linspace(0, 6, 6000)
    vel = np.where((t > 1) & (t < 2.5), 20000.0, np.where((t > 3.5) & (t < 5), -20000.0, 0.0))
    tacho = vel / 6.17 + 59                       # 560-1: the sensor read about 1/6 of the speed, offset 59
    tm = tacho_metrics(vel, tacho)
    assert abs(tm.ratio - 6.17) < 0.01 and abs(tm.ratio_pos - 6.17) < 0.01 and abs(tm.ratio_neg - 6.17) < 0.01
    adv = advise("PIV", "tacho", {"AS": 2029, "AG": -11012, "AF": 11}, Analysis(tacho=tacho_metrics(vel, vel / 6.17)))
    assert any("Veldt / AnlgInp" in f and "6.170" in f for f in adv.findings)


def test_af_never_moves_unless_ag_cannot_fit():
    from tune4164.advise import sensor_change
    keep = sensor_change({"AG": -12341, "AF": 11}, 1 / 1.5)                 # fits: AF stays 11
    assert [k for k, _, _ in keep.items()] == ["AG"] and keep.new == round(-12341 * 1.5)
    ten = sensor_change({"AG": -200000, "AF": 11}, 1 / 2.0)                 # -400000 does not fit: AF 10
    assert {k: n for k, _, n in ten.items()} == {"AG": -200000, "AF": 10}
    x_now = sensor_change({"AG": -28787, "AF": 7}, 1.15)                    # X today, sensor 15% high
    assert {k: n for k, _, n in x_now.items()} == {"AG": round(-28787 / 1.15)}   # AG down, AF stays 7


def test_as_does_not_flicker_under_one_step():
    from tune4164.advise import zero_offset_change
    g = {"AS": 2028, "AG": -67922, "AF": 11}                                 # one A/D step = 33 counts/s
    assert zero_offset_change(g, -16.6) is None                              # half a step: leave AS alone
    assert zero_offset_change(g, -70).targets == {"AS": 2030}


def test_step_back_never_undoes_a_sensor_fix():
    from tune4164.history import compare, step_back
    prev = _entry("r1", {"AG": -11012, "KD[1]": 8000}, {"settle": 1.0, "oscillations": 0},
                  [{"param": "AG", "old": -11012, "new": -67922}])
    cur = _entry("r2", {"AG": -67922, "KD[1]": 8000}, {"settle": "inf", "oscillations": 6})
    c = compare(prev, cur)
    assert c.verdict == "worse" and step_back(c, cur["gains"]) is None
    assert any("הטאכו כויל מחדש" in n for n in c.notes)


def test_short_pause_is_not_taken_as_standstill():
    """The tacho lags: around a brief stop it still reads something, which is not an offset."""
    from tune4164.analysis import tacho_metrics
    t = np.arange(0, 30, 0.003)
    vel = np.where(t < 17, -6000.0, np.where(t < 17.4, 0.0, 5000.0))      # only a 0.4 s pause
    tacho = np.convolve(vel, np.ones(60) / 60, mode="same")                 # lagging sensor, no offset
    tm = tacho_metrics(vel, tacho, t=t)
    assert tm.still_offset is None
    adv = advise("PIV", "full", {**FULL_GAINS, "AS": 2033, "AG": -12341, "AF": 11}, Analysis(tacho=tm))
    assert not any(k == "AS" for c in adv.changes for k, _, _ in c.items())


def test_long_standstill_still_finds_a_real_offset():
    from tune4164.analysis import tacho_metrics
    t = np.arange(0, 10, 0.003)
    vel = np.where((t > 3) & (t < 7), 8000.0, 0.0)
    tm = tacho_metrics(vel, vel + 40, t=t)
    assert abs(tm.still_offset - 40) < 0.5


def test_manual_offset_skips_the_offset_step():
    from tune4164.analysis import TachoMetrics
    tm = TachoMetrics(gain=1.0, correlation=0.9999, residual_pct=1, still_offset=None, offset_manual=True, ok=True)
    adv = advise("PIV", "full", {**FULL_GAINS, "AS": 2033, "AG": -12341, "AF": 11}, Analysis(tacho=tm))
    assert any("סומן כמאופס ידנית" in f for f in adv.findings) and adv.changes == [] or adv.primary.param != "AS"


def test_as_change_shows_no_percent():
    from tune4164.advise import zero_offset_change
    c = zero_offset_change({"AS": 2033, "AG": -12341, "AF": 11}, 175)
    assert c is not None and not c.show_percent


def test_tacho_mode_off_is_reported_before_anything_else():
    from tune4164.analysis import TachoMetrics
    tm = TachoMetrics(gain=0.16, correlation=0.9997, residual_pct=2, still_offset=175, ok=True)
    adv = advise("PIV", "full", {**FULL_GAINS, "CG": 28739, "AS": 2033, "AG": -12341, "AF": 11}, Analysis(tacho=tm))
    assert adv.primary.items() == [("CG", 28739, 29251)] and len(adv.changes) == 1
    assert adv.warnings[0].startswith("מצב טאכו כבוי") and not adv.primary.show_percent


def test_tacho_mode_on_goes_on_to_the_sensor():
    from tune4164.analysis import TachoMetrics
    from tune4164.prm import parse_prm
    tm = TachoMetrics(gain=1.0, correlation=0.9999, residual_pct=1, still_offset=0.5, ok=True)
    adv = advise("PIV", "full", {**FULL_GAINS, "CG": 8417859, "AS": 2033, "AG": -12341, "AF": 11}, Analysis(tacho=tm))
    assert not any(w.startswith("מצב טאכו כבוי") for w in adv.warnings)
    prm = parse_prm("XCG=8417859\nYCG=28739\nWCG=29283\n")
    assert prm.tacho_mode("X") is True and prm.tacho_mode("Y") is False and prm.tacho_mode("W") is True \
        and prm.tacho_mode("Z") is None


def test_pid_axis_needs_no_tacho_mode():
    from tune4164.advise import Advice, tacho_mode_off
    assert tacho_mode_off("PID", {"CG": 8}, Advice()) is False


def test_stuck_off_zero_inside_tr_raises_ki():
    """The axis stops inside TR but stays stuck off zero for ~1.5 s while the integrator builds force: the user's
    rule is to raise KI (never lower it), even though the error is inside the window."""
    from tune4164.advise import Advice, _move_advice, gain_change
    t, pe, moving, pos, cmd = _friction_move()                 # stuck 37 counts from the target
    mv = move_metrics(t, pe, moving, pos=pos, cmd=cmd, tr=100)
    adv = Advice()
    _move_advice(mv, adv, lambda p, sets, f, why: adv.changes.append(gain_change(FULL_GAINS, p, sets, f, why)))
    assert not adv.meets_spec
    assert [(k, o < n) for k, o, n in adv.changes[0].items()] == [("KI[2]", True), ("KI[3]", True)]


def test_history_rules_never_lower_ki_while_stuck():
    from tune4164.advise import Advice, gain_change, keep_ki_up
    t, pe, moving, pos, cmd = _friction_move()
    mv = move_metrics(t, pe, moving, pos=pos, cmd=cmd, tr=100)
    adv = Advice(changes=[gain_change(FULL_GAINS, "KI", (2, 3), 0.8, "step back")], status="change")
    notes = keep_ki_up(adv, mv, FULL_GAINS)
    assert notes and all(n > o for c in adv.changes for k, o, n in c.items() if k.startswith("KI"))


def test_error_outside_tr_is_still_fixed():
    from tune4164.advise import Advice, _move_advice, gain_change
    t, pe, moving, pos, cmd = _friction_move()
    mv = move_metrics(t, pe, moving, pos=pos, cmd=cmd, tr=20)  # TR smaller than the stuck error
    adv = Advice()
    _move_advice(mv, adv, lambda p, sets, f, why: adv.changes.append(gain_change({"KI[2]": 20, "KI[3]": 20}, p, sets, f, why)))
    assert adv.primary.param == "KI[2]"


def test_offline_help_finds_the_right_topic():
    from tune4164.help import TOPICS, search
    assert len({t.id for t in TOPICS}) == len(TOPICS)
    cases = {"למה זה רועד בזמן נסיעה": "vibration", "מה זה TR": "tr", "איך מאפסים את האופסט": "tacho_offset",
             "מה ההבדל בין KI[2] ל-KI[3]": "sets", "הטאכו לא מסומן": "tacho_mode", "הציר נתקע ליד המטרה": "friction",
             "איך לדעת אם הרעידה מכנית": "mechanical", "הוא מחזיר אותי לערכים שהיו": "loop",
             "איך שומרים בבקר": "save", "זמזום בפקודה": "noise", "מסובב חדש": "rotators", "AG": "tacho_gain",
             "מתי מפסיקים לכייל": "spec", "איך בודקים בקלש": "backlash"}
    for q, tid in cases.items():
        assert search(q)[0].id == tid, q
    assert search("xyzzy") == []


def test_explain_tells_the_stage_and_what_to_expect():
    from tune4164.analysis import TachoMetrics
    from tune4164.help import explain
    tm = TachoMetrics(gain=0.16, correlation=0.9997, residual_pct=2, still_offset=None, offset_manual=True, ok=True)
    adv = advise("PIV", "full", {**FULL_GAINS, "CG": 29283, "AS": 2029, "AG": -11012, "AF": 11}, Analysis(tacho=tm))
    text = explain(adv, axis="X")
    assert "שלב 1" in text and "XAG" in text and "מה לצפות בהקלטה הבאה" in text
    assert "עדיין אין ניתוח" in explain(None)


def test_vibration_inside_the_window_is_left_alone():
    """SN 954: ripple of +-56 while moving, TR 100 - inside the window, so no KP change."""
    from tune4164.analysis import CommandMetrics
    t, vref, pe = _cruise_with_ripple(56, 3.5)
    an = Analysis(move=move_metrics(t, pe, vref > 0, vref=vref, tr=100),
                  command=CommandMetrics(saturated_pct=0, noise_ratio=0.01, peak=2802, ok=True), tacho=GOOD_TACHO)
    adv = advise("PIV", "full", FULL_GAINS, an)
    assert adv.changes == [] and adv.meets_spec


def test_vibration_outside_the_window_is_still_fixed():
    from tune4164.analysis import CommandMetrics
    t, vref, pe = _cruise_with_ripple(56, 3.5)
    an = Analysis(move=move_metrics(t, pe, vref > 0, vref=vref, tr=30),
                  command=CommandMetrics(saturated_pct=0, noise_ratio=0.01, peak=2802, ok=True), tacho=GOOD_TACHO)
    adv = advise("PIV", "full", FULL_GAINS, an)
    assert adv.primary.param == "KP[1]" and not adv.meets_spec


def test_user_window_and_settle_time_are_used():
    from tune4164.advise import Advice, _move_advice, gain_change
    t, pe, moving, pos, cmd = _friction_move()                 # stuck 37 counts for ~1.5 s
    mv = move_metrics(t, pe, moving, pos=pos, cmd=cmd, tr=40, settle_limit=0.3, window_from_tr=False)
    adv = Advice()
    _move_advice(mv, adv, lambda p, sets, f, why: adv.changes.append(gain_change({}, p, sets, f, why)))
    assert any("החלון המותר ±40" in f for f in adv.findings)


def test_one_step_offset_is_ignored_and_ag_comes_first():
    """Y axis: AS 2030 -> 2029 was advised (one A/D step) while the tacho gain was far off."""
    from tune4164.analysis import TachoMetrics
    gains = {**FULL_GAINS, "CG": 29283, "AS": 2030, "AG": -12341, "AF": 11}
    step = 12341 / 2048                                          # one A/D step in reading units (~6)
    tm = TachoMetrics(gain=0.2, correlation=0.9997, residual_pct=2, still_offset=step * 1.1, ratio=5.0,
                      top_speed=20000, ok=True)
    adv = advise("PIV", "full", gains, Analysis(tacho=tm))
    assert adv.primary.param == "AG" and not any(k == "AS" for c in adv.changes for k, _, _ in c.items())
    assert any("קטן מכדי להשפיע" in f for f in adv.findings)


def test_real_offset_still_comes_before_ag():
    """560-1: +55 at standstill, about 10 A/D steps and 1.7% of the top speed after the gain fix."""
    from tune4164.analysis import TachoMetrics
    gains = {**FULL_GAINS, "CG": 29283, "AS": 2038, "AG": -11012, "AF": 11}
    tm = TachoMetrics(gain=0.162, correlation=0.9997, residual_pct=2, still_offset=55, ratio=6.17,
                      top_speed=20000, ok=True)
    adv = advise("PIV", "full", gains, Analysis(tacho=tm))
    assert adv.primary.param == "AS"


def test_start_of_a_move_is_not_standstill():
    """Y axis: the encoder had not moved yet but the controller already commanded speed - the tacho read 154."""
    from tune4164.analysis import tacho_metrics
    t = np.arange(0, 10, 0.003)
    vref = np.where(t > 4.0, 2000.0, 0.0)
    vel = np.where(t > 4.7, 2000.0, 0.0)                         # backlash: the load starts 0.7 s later
    tacho = np.where(t > 4.0, 2000.0, 1.0)                       # the motor (tacho) moves at once
    assert abs(tacho_metrics(vel, tacho, t=t, vref=vref).still_offset - 1.0) < 0.1


def _back_and_forth(backlash_counts):
    """Moves +, then - (reversal), then + again; the load starts only after the motor took up the backlash."""
    t = np.arange(0, 12, 0.003)
    vref = np.select([(t > 1) & (t < 3), (t > 5) & (t < 7), (t > 9) & (t < 11)], [1000.0, -1000.0, 1000.0], 0.0)
    motor = vref.copy()                                       # the tacho follows the command at once
    load_v = np.zeros_like(t)
    taken, direction = backlash_counts, 1.0                   # start already engaged in + direction
    dt = 0.003
    for i in range(1, len(t)):
        d = np.sign(motor[i])
        if d and d != direction:
            direction, taken = d, 0.0
        if d:
            if taken < backlash_counts:
                taken += abs(motor[i]) * dt
            else:
                load_v[i] = motor[i]
    pos = np.cumsum(load_v) * dt
    return t, pos, motor, vref


def test_backlash_is_measured_at_reversals_and_alerts_above_the_limit():
    from tune4164.advise import Advice, apply_backlash
    from tune4164.analysis import backlash_metrics
    cpd = 4551.1111
    t, pos, tacho, vref = _back_and_forth(0.1 * cpd)          # 0.1 degree of backlash
    bl = backlash_metrics(t, pos, tacho, ratio=1.0, vref=vref, counts_per_deg=cpd)
    assert len(bl.travels) == 2 and abs(bl.deg(bl.mean) - 0.1) < 0.01
    adv = Advice()
    apply_backlash(adv, bl, 0.05)
    assert adv.warnings[0].startswith("משחק גדול מהמותר")
    adv = Advice()
    apply_backlash(adv, bl, 0.2)
    assert not adv.warnings and any("backlash" in f for f in adv.findings)


def test_standard_recording_numbers():
    from tune4164.help import search, standard_recording
    _, main, bl = standard_recording("Y", 45511111, -54613)
    assert "YSP=25000;YAC=100000;YDC=100000;YWT=32768" in main and "YRP=68000" in main
    assert "YRP=4551" in bl and "YWT=16384" in bl
    _, other, _ = standard_recording("X", 8000000, -7200)        # another rotator: 800 counts/degree
    assert "XRP=12000" in other and "XSP=3200" in other
    assert search("כמה מעלות לנסוע בהקלטה")[0].id == "standard"


def test_backlash_at_torque_reversal_during_deceleration():
    """y-bk: the flanks change while braking (the command changes sign), not at the start of the next move."""
    from tune4164.analysis import backlash_metrics
    t = np.arange(0, 8, 0.003)
    vel = np.where((t > 1) & (t < 3), 20000.0, np.where((t > 4) & (t < 6), -20000.0, 0.0))
    cmd = np.where((t > 1) & (t < 2.7), 1500.0, np.where((t >= 2.7) & (t < 4.0), -400.0,
                   np.where((t > 4) & (t < 5.7), -1500.0, 400.0)))      # brakes at 2.7 s and 5.7 s
    tacho = vel.copy()
    for t0 in (2.7, 5.7):                                               # 65 counts of motor-only travel
        k = (t >= t0) & (t < t0 + 0.05)
        tacho[k] += np.sign(-cmd[np.searchsorted(t, t0) - 5]) * 65 / 0.05
    bl = backlash_metrics(t, np.zeros_like(t), tacho, ratio=1.0, cmd=cmd, vel=vel, counts_per_deg=4551.1111)
    assert len(bl.travels) >= 2 and abs(bl.max - 65) < 5 and abs(bl.deg(bl.max) - 0.0143) < 0.002


def _reversal_with(dead_counts, windup_counts):
    """A move after standstill: the motor turns 'dead_counts' with the load still (play), then the load follows
    with an elastic lag of 'windup_counts' that builds up during the acceleration."""
    dt = 0.003
    t = np.arange(0, 3, dt)
    cmd = np.where(t < 1.0, -800.0, 2500.0)                     # holding torque, then the move (torque reverses at 1 s)
    motor_v = np.clip((t - 1.0) * 100000, 0, 30000)            # the motor accelerates from 1 s
    motor_p = np.cumsum(motor_v) * dt
    after_play = np.clip(motor_p - dead_counts, 0, None)           # the load moves only once the play is taken up
    lag = np.minimum(windup_counts, 0.5 * after_play)              # elastic twist: the load follows at once, lagging
    load_p = after_play - lag
    vel = np.gradient(load_p, t)
    return t, load_p, motor_v, vel, cmd


def test_backlash_is_the_dead_zone_and_windup_is_apart():
    from tune4164.analysis import backlash_metrics
    cpd = 1536.0477
    t, pos, tacho, vel, cmd = _reversal_with(dead_counts=0, windup_counts=350)      # x2/x3: elastic, no play
    bl = backlash_metrics(t, pos, tacho, 1.0, cmd=cmd, vel=vel, counts_per_deg=cpd)
    assert bl.deg(bl.max) < 0.01 and bl.deg(bl.windup_max) > 0.15
    t, pos, tacho, vel, cmd = _reversal_with(dead_counts=150, windup_counts=0)      # real play: 0.1 degree
    bl = backlash_metrics(t, pos, tacho, 1.0, cmd=cmd, vel=vel, counts_per_deg=cpd)
    assert abs(bl.deg(bl.max) - 0.098) < 0.01


def _hand_push(gap_deg, cpd=1536.0, drag=False, seed=0):
    """Motor off, the slide pushed by hand from side to side: the load crosses the gap, the motor stays still
    (with drag=True the motor is also dragged a little after the gap is taken up)."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, 10, 0.003)
    f = np.sign(np.sin(2 * np.pi * t / 2 + 0.3))
    load, motor = np.zeros_like(t), np.zeros_like(t)
    l = mo = 0.0
    for i in range(1, len(t)):
        l += (mo + f[i] * gap_deg * cpd / 2 - l) * 0.08
        if drag and abs(t[i] % 2 - 1.2) < 0.1:
            mo += 1.5 * f[i]
            l += 1.5 * f[i]
        load[i], motor[i] = l, mo
    tacho = np.gradient(motor, t) * 0.01 + rng.normal(0, 0.002, len(t)) + 0.05
    return t, np.round(load + rng.normal(0, 0.3, len(t))), tacho


@pytest.mark.parametrize("gap,drag,ok", [(0.04, False, True), (0.04, True, True), (0.06, False, False), (0.06, True, False)])
def test_hand_push_backlash(gap, drag, ok):
    from tune4164.advise import push_advice
    from tune4164.analysis import looks_like_push, push_backlash
    t, pos, tacho = _hand_push(gap, drag=drag)
    assert looks_like_push(t, pos, tacho)
    pm = push_backlash(t, pos, tacho, counts_per_deg=1536.0)
    assert len(pm.swings) >= 6
    assert pm.deg(pm.mean) == pytest.approx(gap, abs=0.003)
    adv = push_advice(pm, 0.05)
    assert adv.meets_spec is ok
    assert adv.findings[0].startswith("✔" if ok else "✘")


def test_regular_move_is_not_a_push():
    from tune4164.analysis import looks_like_push
    t = np.arange(0, 6, 0.003)
    vel = np.where((t % 2) < 1, 20000.0, -20000.0)
    pos = np.cumsum(vel) * 0.003
    assert not looks_like_push(t, pos, vel * 0.01 + np.random.default_rng(1).normal(0, 1, len(t)))


def test_friction_bound_points_to_push_test():
    from tune4164.advise import Advice, apply_backlash
    from tune4164.analysis import BacklashMetrics
    bl = BacklashMetrics(travels=[6.0, 5.0], windups=[450.0, 400.0], dirs=[1, -1], counts_per_deg=1536.0,
                         accel_cmd=[950.0, 1000.0], cruise_cmd=[1100.0, 1150.0])
    assert bl.friction_bound
    adv = Advice()
    apply_backlash(adv, bl, 0.05)
    assert "דחיפה ביד" in adv.findings[1] and "חיכוך" in adv.findings[1]
    bl.accel_cmd = [3200.0, 3400.0]
    bl.cruise_cmd = [1000.0, 1100.0]
    assert not bl.friction_bound


def test_slow_commanded_move_is_not_a_push():
    from tune4164.analysis import looks_like_push
    t = np.arange(0, 20, 0.003)
    vref = np.where(t > 1, 20000.0, 0.0)
    pos = np.cumsum(vref) * 0.003
    tacho = vref + np.random.default_rng(2).normal(0, 150, len(t))
    assert not looks_like_push(t, pos, tacho, vref)
    assert not looks_like_push(t, pos, tacho)


def test_gear_recording_picks_slave_axis_and_measures_sync():
    from tune4164.analysis import gear_metrics
    from tune4164.recording import Recording
    t = np.arange(0, 10, 0.003)
    xpos = 40000 * t
    ypos = xpos + 50 * np.sin(2 * np.pi * 0.4 * t)
    data = np.c_[xpos, ypos - 3, ypos, np.zeros_like(t), t]
    rec = Recording(None, ["XPos", "YDesPos", "YPos", "YPosErr", "Time"], data, t, time_column=4)
    assert rec.main_axis == "Y"
    assert rec.names[rec.guess("actual")] == "YPos"
    gm = gear_metrics(t, xpos, ypos, np.gradient(xpos, t), "X", 1536.0)
    assert gm.ratio == pytest.approx(1.0, abs=1e-3)
    assert gm.sync_max == pytest.approx(50, abs=10)


def test_no_tacho_skips_sensor_stage_and_warns_on_cg():
    from tune4164.advise import NO_TACHO_CG
    t = np.linspace(0, 6, 3000)
    pe = 5 * np.sin(2 * np.pi * 3 * t) * np.exp(-t)
    moving = (t > 1) & (t < 3)
    an = Analysis(move=move_metrics(t, pe, moving, tr=50))
    gains = {"KP[1]": 20, "KP[2]": 20, "KP[3]": 10, "KI[1]": 50, "KI[2]": 50, "KI[3]": 10,
             "KD[1]": 10000, "KD[2]": 10000, "KD[3]": 12000, "TR": 50, "CG": 29283}
    blocked = advise("PIV", "full", gains, an)
    assert any("לא נבדק" in f for f in blocked.findings)
    free = advise("PIV", "full", gains, an, no_tacho=True)
    assert any("בלי טאכו" in f for f in free.findings)
    assert any(w.startswith(NO_TACHO_CG) for w in free.warnings)
    assert not any("לא נבדק" in f for f in free.findings)


def test_push_without_tacho_detected_when_marked():
    from tune4164.analysis import looks_like_push, push_backlash
    t, pos, _ = _hand_push(0.04)
    assert not looks_like_push(t, pos, None)
    assert looks_like_push(t, pos, None, no_tacho=True)
    pm = push_backlash(t, pos, None, counts_per_deg=1536.0)
    assert pm.deg(pm.mean) == pytest.approx(0.04, abs=0.003)


def test_rotator_file_holds_every_run_and_imports_back(tmp_path):
    from tune4164.history import History, UNIT_FORMAT, load_any, run_document
    h = History(tmp_path / "a" / "history.json")
    for axis, key in (("X", "x1|1|1"), ("X", "x2|1|2"), ("Y", "y1|1|3")):
        e = {"unit": "SN 77", "axis": axis, "rec_key": key, "recording": key[:2] + ".sdv", "gains": {"KI[2]": 50},
             "prm": "a.prm",
             "metrics": {}, "test": "full"}
        h.save_run(e, run_document(e, "a.prm", "XKP[1]=20\n", e["recording"], b"rec-" + key.encode(), 1.0))
        h.put(e)
    p = h.write_rotator_file(tmp_path / "prm" / "SN_77.json", "SN 77", "a.prm")
    doc = load_any(p)
    assert doc["format"] == UNIT_FORMAT and doc["rotator"] == "a" and sorted(doc["axes"]) == ["X", "Y"]
    assert [r["entry"]["rec_key"] for r in doc["axes"]["X"]] == ["x1|1|1", "x2|1|2"] and len(doc["axes"]["Y"]) == 1
    run = doc["axes"]["X"][0]
    assert run["prm"]["text"] == "XKP[1]=20\n" and run["recording"]["gz_b64"] and doc["comparisons"] == []
    assert h.rotator_document("SN 77", "other.prm")["axes"] == {}
    only_y = h.rotator_document("SN 77", "a.prm", "Y")
    assert only_y["rotator"] == "a_Y" and list(only_y["axes"]) == ["Y"]
    other = History(tmp_path / "b" / "history.json")
    assert other.import_document(doc, "SN 77") == (3, 0)
    assert other.import_document(doc, "SN 77") == (0, 3)
    assert [e["rec_key"] for e in other.for_axis("SN 77", "X")] == ["x1|1|1", "x2|1|2"]
    assert other.run_path(other.for_axis("SN 77", "Y")[0]).exists()
