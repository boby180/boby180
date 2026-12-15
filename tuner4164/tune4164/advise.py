"""Rule-based tuning advice from the metrics, following the C&RS "SC-AT PIV Control Loop Tuning
Guidelines" (Rev 2.0) for PIV and the usual PID practice:

PIV (inner velocity loop KD + KI, outer position loop KP):
  1. velocity step with KP=0, KI=0: raise KD to the stability limit, use 1/3..1/4 of it;
  2. raise KI until the velocity step damping is below ~0.4;
  3. then raise KP; the position loop must stay at least 2x slower than the velocity loop
     (KP too high gives low-frequency oscillation, as in the guide's KP=120 vs 60 example).
Advice is one change at a time, of about 20-40%, never absolute "final" values.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .analysis import Analysis
from .prm import CG_TACHO_BIT

TESTS = {
    "full": "בדיקה מלאה: חיישן מהירות ואז הלולאה (מומלץ)",
    "tacho": "השוואת חיישן מהירות (Tacho) לאנקודר",
    "velocity_step": "צעד מהירות (KP=0)",
    "position_step": "צעד מיקום קטן",
    "move": "תנועה רגילה לנקודה (PTP)",
    "push": "בדיקת משחק: מנוע כבוי, דחיפה ביד",
}


ALL = (1, 2, 3)   # the whole loop: in motion, after motion, standing still
STOP = (2, 3)     # after the profile ends: settling into the target and holding it
SET_NAMES = {1: "בזמן תנועה", 2: "אחרי סוף התנועה", 3: "בעמידה"}


def _scale(old: int, factor: float) -> int:
    v = int(round(old * factor))
    if v == old:
        v += (1 if factor > 1 else -1) * (1 if old >= 0 else -1)
    return v if old < 0 else max(0, v)  # AG may be negative; loop gains never are


@dataclass
class Change:
    param: str                     # e.g. "KP[2]" or "AG"
    old: int | None
    factor: float
    reason: str
    extra: tuple = ()              # more (param, old) pairs changed by the same factor, e.g. KP[3]
    targets: dict = field(default_factory=dict)   # explicit new values (set by the loop guard)

    def _new_of(self, k: str, o: int | None) -> int | None:
        if o is None:
            return None
        return self.targets[k] if k in self.targets else _scale(o, self.factor)

    @property
    def new(self) -> int | None:
        return self._new_of(self.param, self.old)

    def items(self) -> list[tuple[str, int | None, int | None]]:
        """Every parameter this change touches: (param, old, new)."""
        pairs = [(self.param, self.old)] + list(self.extra)
        return [(k, o, self._new_of(k, o)) for k, o in pairs]

    @property
    def complete(self) -> bool:
        return all(o is not None for _, o, _ in self.items())

    @property
    def label(self) -> str:
        return ", ".join(k for k, _, _ in self.items())

    @property
    def show_percent(self) -> bool:
        return self.param not in ("AS", "CG")   # an offset / a bit field: a percent means nothing

    @property
    def percent(self) -> int:
        if self.param in self.targets and self.old and self.param != "AG":   # AG may move together with AF
            return int(round((self.targets[self.param] / self.old - 1) * 100))
        return int(round((self.factor - 1) * 100))


AG_LIMIT = 300000         # the largest AG the controller takes (about 300000, per the user)
AF_DEFAULT = 11           # the usual AF; the advice never moves AF unless AG would leave its range
BIG_SENSOR_FIX = 0.25     # above this, AG is fixed together with an equivalent KP/KI/KD change


def sensor_warning(meas_gain: float) -> str:
    pct = abs(meas_gain) * 100
    out = (f"חיישן המהירות (הטאכו) לא מכויל: הוא קורא {pct:.1f}% ממהירות האנקודר (צריך 98%-102%). "
           f"מתקנים אותו לפני כל שינוי אחר, כי לולאת המהירות עובדת לפיו.")
    if abs(abs(meas_gain) - 1) > BIG_SENSOR_FIX:
        out += (" פער כל כך גדול אומר בדרך כלל שה-AG הועתק ממסובב אחר: אנקודר ברזולוציה אחרת (PA[43]), "
                "תמסורת אחרת או טאכו אחר.")
    return out


def sensor_change(gains: dict, meas_gain: float) -> Change | None:
    """AG (and AF only when AG would leave its range) so the sensor reads the encoder speed.
    Nothing else changes: the speed sensor is fixed first, on its own."""
    ag, af = gains.get("AG"), gains.get("AF")
    if ag is None:
        return None
    f = 1.0 / abs(meas_gain)
    targets, extra = {}, []
    reason = (f"החיישן קורא {abs(meas_gain) * 100:.1f}% ממהירות האנקודר. לפי המדריך (סעיף 3.2) הם צריכים להיות שווים. "
              f"ההגבר של החיישן הוא AG×2^-AF, ולכן AG חדש = AG × (Veldt / AnlgInp) = {ag} × {f:.3f}"
              f" = {int(round(ag * f))}.")
    if af is None:
        targets["AG"] = int(round(ag * f))
    else:
        total = ag * 2.0 ** -af * f                       # the sensor gain we want, AG x 2^-AF
        af_new = af                                       # AF does not move unless AG cannot fit
        while abs(total * 2.0 ** af_new) > AG_LIMIT and af_new > 0:
            af_new -= 1
        ag_new = int(round(total * 2.0 ** af_new))
        targets["AG"] = ag_new
        if af_new != af:
            extra.append(("AF", af))
            targets["AF"] = af_new
            reason += (f" עם AF={af}, AG היה יוצא {int(round(total * 2.0 ** af))}, מחוץ לטווח של AG (±{AG_LIMIT}). "
                       f"לכן AF יורד ל-{af_new} (כל 1 פחות מכפיל את ההגבר פי 2): AG={ag_new}, AF={af_new}.")
    if abs(f - 1) > BIG_SENSOR_FIX:
        reason += (f" זה שינוי גדול (פי {f:.1f}): בודקים במהירות נמוכה עם יד על לחצן החירום.")
    return Change("AG", ag, f, reason, tuple(extra), targets)


def gain_change(gains: dict, base: str, sets: tuple, factor: float, why: str) -> Change:
    keys = [f"{base}[{i}]" for i in sets]
    return Change(keys[0], gains.get(keys[0]), factor, why, tuple((k, gains.get(k)) for k in keys[1:]))


@dataclass
class Advice:
    status: str = "ok"                 # ok | change | stop
    findings: list[str] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)   # first one = do this now
    warnings: list[str] = field(default_factory=list)
    meets_spec: bool = False           # every error is inside the allowed window: calibration is done

    @property
    def primary(self) -> Change | None:
        return self.changes[0] if self.changes else None


def _fmt_z(z: float | None) -> str:
    return "מעל 0.9 (בלי חריגה)" if z is None else f"{z:.2f}"


NO_TACHO_CG = "ב-CG מסומן מצב טאכו"


def advise(mode: str, test: str, gains: dict[str, int | None], an: Analysis, no_tacho: bool = False) -> Advice:
    adv = Advice(warnings=list(an.warnings))
    g = lambda k: gains.get(k)  # noqa: E731
    add = lambda p, sets, f, why: adv.changes.append(gain_change(gains, p, sets, f, why))  # noqa: E731

    if test == "full":
        return _full(mode, gains, an, adv, no_tacho)
    if test == "tacho" and no_tacho:
        adv.status = "stop"
        adv.findings.append("המסובב מסומן \"בלי טאכו\", ולכן אין מה לבדוק בהשוואת טאכו. בוחרים \"בדיקה מלאה\".")
        return adv

    cmd = an.command if test != "tacho" else None   # a sensor check advises the sensor only
    if cmd and cmd.ok:
        adv.findings.append(f"פקודת הדרייבר: שיא {cmd.peak:.0f}, רוויה {cmd.saturated_pct:.1f}% מהזמן, "
                            f"רעש {cmd.noise_ratio:.2f}")
        if cmd.saturated_pct > 2:
            adv.status = "stop"
            adv.findings.append("הפקודה למנוע מגיעה לתקרה (רוויה). במצב כזה ההקלטה לא מייצגת את הכיול. "
                                "הקטן מהירות או תאוצה בבדיקה והקלט שוב. אל תשנה כיול לפי ההקלטה הזו.")
            return adv
        if cmd.noise_ratio > 0.15:
            add("KD", ALL, 0.8, "פקודת הדרייבר רועשת (קפיצות בין דגימות). בדרך כלל זה KD גבוה מדי, "
                           "מה שנשמע כזמזום או שריקה. שקול גם מסנן מסדר 2 (100-400Hz) כפי שהיצרן ממליץ.")

    if test == "tacho":
        if tacho_mode_off(mode, gains, adv):
            return adv
        tm = an.tacho
        if not (tm and tm.ok):
            adv.findings.append(tm.note if tm else "בחר עמודת מהירות מהאנקודר ועמודת חיישן מהירות")
            adv.status = "stop"
            return adv
        _sensor_checks(tm, gains, adv)
        adv.findings.append("ההקלטה הזו בודקת את חיישן המהירות, לא את הכיול של KP/KI/KD. להמלצות על הכיול צריך "
                            "הקלטה עם מיקום רצוי / שגיאת מיקום ופקודת דרייבר.")
        if adv.changes:
            adv.status = "change"
        return adv

    if test == "velocity_step" and mode == "PIV":
        if g("KP[1]"):
            adv.warnings.append("בבדיקת צעד מהירות היצרן מכבה את לולאת המיקום (KP=0). ב-PRM הזה KP אינו 0, "
                                "ולכן ההמלצות ל-KD/KI פחות מדויקות.")
        s = an.step
        if not (s and s.ok):
            adv.findings.append(s.note if s else "לא נבחר אות מהירות לניתוח")
            adv.status = "stop"
            return adv
        adv.findings.append(f"תגובת המהירות: חריגה {s.overshoot_pct:.0f}%, ריסון ζ≈{_fmt_z(s.damping)}, "
                            f"תנודות {s.oscillations}" + (f" ב-{s.osc_freq:.0f}Hz" if s.osc_freq else ""))
        if s.oscillations >= 6 or (s.damping is not None and s.damping < 0.15):
            add("KD", ALL, 0.6, "לולאת המהירות קרובה לגבול היציבות (תנודות כמעט בלי דעיכה). "
                           "לפי המדריך, KD צריך להיות פי 3-4 מתחת לגבול היציבות.")
        elif s.damping is None or s.damping > 0.6:
            f = 1.5 if s.steady_error_pct > 2 else 1.3
            add("KI", ALL, f, f"התגובה מרוסנת מדי ואיטית (ζ {_fmt_z(s.damping)}). לפי המדריך מעלים KI עד ריסון "
                         f"של פחות מ-0.4 בצעד מהירות.")
        elif s.damping < 0.25:
            add("KI", ALL, 0.8, f"ריסון נמוך (ζ≈{s.damping:.2f}): הרבה חריגה בצעד המהירות. מורידים KI מעט.")
        else:
            adv.findings.append("לולאת המהירות נראית טובה. השלב הבא לפי המדריך: להחזיר ולכייל את KP "
                                "בצעדי מיקום קטנים.")
    elif test in ("position_step", "velocity_step"):
        s = an.step
        if not (s and s.ok):
            adv.findings.append(s.note if s else "לא נבחר אות מיקום לניתוח")
            adv.status = "stop"
            return adv
        adv.findings.append(f"תגובת המיקום: חריגה {s.overshoot_pct:.0f}%, ריסון ζ≈{_fmt_z(s.damping)}, "
                            f"תנודות {s.oscillations}" + (f" ב-{s.osc_freq:.0f}Hz" if s.osc_freq else "")
                            + (f", התייצבות {s.settling_time * 1000:.0f}ms" if s.settling_time is not None else
                               ", לא התייצב עד סוף ההקלטה"))
        if mode == "PID" and s.osc_freq and s.osc_freq > 40 and s.oscillations >= 4:
            add("KD", ALL, 0.8, f"תנודה מהירה ({s.osc_freq:.0f}Hz): ב-PID זה בדרך כלל KD גבוה מדי.")
        if s.overshoot_pct > 25 or (s.damping is not None and s.damping < 0.3) or s.oscillations >= 4:
            if mode == "PID" and s.oscillations < 4:
                add("KD", ALL, 1.25, "חריגה גדולה מעבר ליעד עם מעט תנודות: ב-PID מוסיפים ריסון (KD).")
            add("KP", ALL, 0.75, "חריגה ותנודות סביב היעד: KP גבוה מדי. במדריך, הורדת KP מ-120 ל-60 העלימה "
                            "תנודות דומות. לולאת המיקום צריכה להיות איטית לפחות פי 2 מלולאת המהירות.")
        elif s.overshoot_pct > 10:
            add("KP", ALL, 0.85, "חריגה בינונית מעבר ליעד. הורדה קטנה של KP תרגיע אותה.")
        elif s.overshoot_pct < 2:
            add("KP", ALL, 1.2, "הציר מגיע ליעד בלי שום חריגה (מרוסן מאוד). אם רוצים הגעה מהירה יותר, יש מקום "
                           "להעלות KP. אם המהירות הנוכחית מספיקה, אפשר להשאיר.")
        if abs(s.steady_error_pct) > 1:
            add("KI", ALL, 1.25, f"נשארת שגיאה קבועה של {s.steady_error_pct:.1f}% מהצעד: מעלים KI "
                            f"(ובודקים ש-IS לא נמוך מדי).")
        if mode == "PID" and s.oscillations >= 6 and s.overshoot_pct < 5:
            add("KI", ALL, 0.75, "תנודה קטנה ומתמשכת סביב היעד (Limit Cycle): KI גבוה מדי, או חיכוך/משחק במכניקה.")
        if not adv.changes:
            adv.findings.append("התגובה נראית טובה. אין צורך לשנות.")
    else:  # point-to-point move judged from the position error
        mv = an.move
        if not (mv and mv.ok):
            adv.findings.append(mv.note if mv else "לא נבחרה עמודת שגיאת מיקום (PE)")
            adv.status = "stop"
            return adv
        _move_advice(mv, adv, add, an.command)
        if not adv.changes:
            adv.findings.append("התנועה נראית טובה. אין צורך לשנות.")

    if adv.changes and adv.status != "stop":
        adv.status = "change"
    return adv


VIB_COUNTS = 20      # ripple amplitude (counts) while cruising that counts as vibration
SETTLE_OK = 0.3      # s: inside TR this fast after the stop is fine
NOISY_CMD = 0.5      # driver-command jitter that counts as very noisy


STUCK_SLOW = 1.0   # s: the axis stays stuck after the stop longer than this -> the integrator is too slow


def stuck_at_stop(mv) -> bool:
    """After the stop the axis is stuck off zero (friction) and the integrator frees it slowly or not at all,
    without jumping over to the other side: KI is too low, never too high."""
    return bool(mv and getattr(mv, "stick", False) and not mv.stick_jump_over
                and (mv.stuck_time is None or mv.stuck_time > STUCK_SLOW))


def keep_ki_up(adv: Advice, mv, gains: dict) -> list[str]:
    """Last word on KI after the history rules (step back, loop guard): while the axis gets stuck off zero after
    the stop, KI[2]/KI[3] are never lowered; a raise is put back if those rules took it away."""
    if not stuck_at_stop(mv):
        return []
    notes = []
    def lowers_ki(c):
        return any(k in ("KI[2]", "KI[3]") and o is not None and n is not None and n < o for k, o, n in c.items())
    dropped = [c for c in adv.changes if lowers_ki(c)]
    if dropped:
        adv.changes = [c for c in adv.changes if c not in dropped]
        notes.append("לא מורידים KI: אחרי העצירה הציר נתקע ולא מגיע לאפס, וזה סימן ש-KI נמוך מדי. ההמלצה להוריד KI "
                     "(מההשוואה להקלטה קודמת) בוטלה.")
    raises = any(k in ("KI[2]", "KI[3]") and o is not None and n is not None and n > o
                 for c in adv.changes for k, o, n in c.items())
    if not raises and all(gains.get(k) for k in ("KI[2]", "KI[3]")):
        adv.changes.insert(len(adv.changes) if adv.changes else 0, gain_change(gains, "KI", STOP, 1.3,
                                          "אחרי העצירה הציר נתקע ולא מגיע לאפס: האינטגרל בונה את הכוח לאט מדי מול "
                                          "החיכוך. מעלים KI[2] ו-KI[3]. אם הציר יתחיל לקפוץ לצד השני של המטרה, חוזרים "
                                          "חצי דרך. משנים רק את [2] ו-[3]."))
        adv.status = "change"
    return notes


def _move_advice(mv, adv: Advice, add, cmd=None) -> None:
    fol = [abs(x) for x in (mv.following_pos, mv.following_neg) if x is not None]
    if fol:
        adv.findings.append(f"פיגור בזמן נסיעה במהירות קבועה: {max(fol):.0f} ספירות"
                            + (f", אדוות ±{mv.cruise_ripple:.0f}" if mv.cruise_ripple is not None else ""))
    win = mv.in_target
    wname = "" if not win else (f"TR=±{win:.0f}" if mv.window_from_tr else f"החלון המותר ±{win:.0f}")
    noisy = cmd is not None and cmd.ok and cmd.noise_ratio > NOISY_CMD
    # inside the allowed window while moving: nothing to calibrate there, whatever the ripple looks like
    motion_ok = bool(win) and (mv.cruise_peak is None or mv.cruise_peak <= win)
    if win and mv.cruise_peak is not None:
        adv.findings.append(("✔ " if motion_ok else "✘ ") + f"בזמן נסיעה השגיאה מגיעה עד ±{mv.cruise_peak:.0f} "
                            + ("בתוך " if motion_ok else "מחוץ ל") + wname + ".")
    shaking = mv.vib_amp > max(VIB_COUNTS, 2 * mv.tolerance) and not motion_ok
    if noisy and motion_ok:
        adv.findings.append(f"פקודת הדרייבר רועשת (רעש {cmd.noise_ratio:.2f}). השגיאה בתוך החלון, ולכן לא משנים בגלל זה; "
                            "אם יש זמזום או שהמנוע מתחמם, שקול להוריד KD או מסנן מסדר 2.")
    # vibration while moving comes first: nothing else can be judged while the axis shakes
    if shaking or (noisy and not motion_ok):
        what = (f"רעידות בזמן הנסיעה: שגיאת המיקום רועדת ±{mv.vib_amp:.0f} ספירות"
                + (f" בתדר של כ-{mv.vib_freq:.1f}Hz" if mv.vib_freq else "") if shaking else "")
        if noisy:
            what += ("; " if what else "") + f"פקודת הדרייבר רועשת מאוד (רעש {cmd.noise_ratio:.2f})"
        adv.findings.append("✘ " + what + ". מתקנים את זה לפני ההתייצבות והחיכוך.")
        if noisy or (mv.vib_freq or 0) > 15:
            add("KD", ALL, 0.5 if (noisy and cmd.noise_ratio > 0.8) or mv.vib_amp > 3 * VIB_COUNTS else 0.7,
                "לולאת המהירות חזקה מדי: פקודת הדרייבר קופצת והציר רועד. מורידים KD (בשלוש הקבוצות). אחרי תיקון "
                "גדול של AG זה צפוי: הגבר הטאכו גדל, ולכן אותו KD נותן לולאת מהירות חזקה יותר באותו יחס.")
        else:
            add("KP", ALL, 0.75, f"רעידה איטית בזמן הנסיעה ({mv.vib_freq:.1f}Hz) עם פקודת דרייבר חלקה: לולאת המיקום "
                                 "חזקה מדי. מורידים KP. אם זה לא עוזר, הרעידה כנראה מכנית (תמסורת או אנקודר), "
                                 "ובודקים אם התדר שלה משתנה עם המהירות.")
        return
    if not mv.has_stop:
        if motion_ok:
            adv.meets_spec = True
            adv.findings.append(f"✔ עומד בדרישות בזמן נסיעה ({wname}). אין עצירה בהקלטה לבדיקה.")
    if not mv.has_stop:
        adv.findings.append(mv.note)
        return
    adv.findings.append(
        f"אחרי העצירה ב-{mv.stop_time:.2f}s: שיא שגיאה {mv.end_error_peak:.0f}, "
        + ((f"בתוך TR תוך {mv.settle_tr * 1000:.0f}ms" if mv.settle_tr is not None else "לא נשאר בתוך TR")
           if mv.in_target else
           (f"התייצבות תוך {mv.settle_after_end * 1000:.0f}ms" if mv.settle_after_end is not None else "לא התייצב"))
        + f", שגיאה סופית {mv.final_error:.0f} "
        + (f"(TR={mv.in_target:.0f})" if mv.in_target else f"(סף {mv.tolerance:.0f})")
        + (f", תנודה {mv.residual_freq:.1f}Hz" if mv.residual_freq else ""))
    stop_note = " משנים רק את [2] ו-[3] (אחרי סוף התנועה ובעמידה). [1] בזמן תנועה נשאר כמו שהוא."
    tr = mv.in_target
    stuck_long = stuck_at_stop(mv)
    if tr and not stuck_long:
        stop_ok = None
        if mv.end_error_peak <= tr:
            stop_ok = f"אחרי העצירה השגיאה (שיא {mv.end_error_peak:.0f}) נשארת בתוך {wname}"
        elif mv.settle_tr is not None and mv.settle_tr <= mv.settle_limit:
            stop_ok = f"אחרי העצירה הציר נכנס ל-{wname} תוך {mv.settle_tr * 1000:.0f}ms ונשאר בו"
        if stop_ok:
            if motion_ok:
                adv.meets_spec = True
                adv.findings.append(f"✔ עומד בדרישות: בזמן נסיעה ובעצירה השגיאה בתוך {wname}. {stop_ok}. "
                                    "לא ממשיכים לכייל: כל שינוי נוסף רק מסכן את מה שכבר עובד.")
            else:
                adv.findings.append(f"✔ {stop_ok}: תקין, לא משנים כלום בשלב העצירה.")
            return
        if mv.settle_tr is not None:
            adv.findings.append(f"הציר נכנס ל-{wname} רק אחרי {mv.settle_tr * 1000:.0f}ms "
                                f"(מותר {mv.settle_limit * 1000:.0f}ms).")
        else:
            adv.findings.append(f"✘ אחרי העצירה הציר לא נשאר בתוך {wname} עד סוף העמידה.")
    if mv.stick and (stuck_long or not (tr and abs(mv.stuck_error) <= tr)):
        if stuck_long and tr and abs(mv.stuck_error) <= tr:
            adv.findings.append(f"השגיאה בעצירה בתוך {wname}, אבל הציר לא מגיע לאפס: הוא נתקע ב-\u200e{mv.stuck_error:.0f}\u200e "
                                "ספירות והאינטגרל בונה כוח לאט. מעלים KI (לא מורידים).")
        free = (f"עד שהציר השתחרר אחרי {mv.stuck_time:.1f} שניות" if mv.stuck_time is not None
                else "והציר לא השתחרר עד סוף העמידה")
        adv.findings.append(f"חיכוך (stick-slip): אחרי העצירה הציר נתקע בשגיאה של \u200e{mv.stuck_error:.0f}\u200e ספירות. "
                            f"הפקודה למנוע השתנתה לאט מ-\u200e{mv.cmd_at_stop:.0f}\u200e ל-\u200e{mv.breakaway_cmd:.0f}\u200e (האינטגרל בונה כוח) "
                            f"{free}. זה לא רעש ולא תנודה, ומסנן לא יעזור כאן.")
        if mv.stick_jump_over:
            add("KI", STOP, 0.8, "אחרי השחרור הציר קופץ לצד השני של המטרה ונתקע שוב (נדנוד חיכוך): האינטגרל חזק מדי "
                                 "ביחס לחיכוך. מורידים מעט KI." + stop_note)
        else:
            add("KI", STOP, 1.3, "האינטגרל בונה את הכוח לאט מדי מול החיכוך, ולכן הציר נשאר תקוע. מעלים KI כדי "
                                 "שהפקודה תגיע מהר יותר לכוח השחרור. אם אחרי השינוי הציר יתחיל לקפוץ לצד השני של "
                                 "המטרה, זה סימן שהגזמנו וחוזרים חצי דרך." + stop_note)
        return
    slow = mv.residual_freq is not None and mv.residual_freq < 1.0
    wobbles = (mv.sustained or mv.oscillations >= 3) and not (tr and mv.settle_tr is not None)  # inside TR: fine
    settle = mv.settle_tr if tr else mv.settle_after_end
    if wobbles and slow:
        add("KI", STOP, 0.7, f"נדנוד איטי אחרי העצירה ({mv.residual_freq:.2f}Hz, מחזור של כ-"
                             f"{1 / mv.residual_freq:.0f} שניות). תנודה איטית כזו נגרמת בדרך כלל מהאינטגרל (KI) "
                             f"יחד עם חיכוך, ולא מ-KP: האינטגרל מצטבר עד שהציר קופץ ועובר את המטרה. מורידים KI."
                             + stop_note + " אם אין שיפור, מחזירים את KI ומנסים להוריד KP[2]/KP[3].")
    elif mv.sustained:
        add("KP", STOP, 0.7, "הציר ממשיך להתנדנד עד סוף העמידה. מתחילים בהורדת KP." + stop_note)
    elif wobbles:
        add("KP", STOP, 0.8, "יש תנודה אחרי העצירה: KP גבוה מדי (לולאת מיקום מהירה מדי)." + stop_note)
    elif settle is not None and settle > (mv.settle_limit if tr else SETTLE_OK):
        add("KP", STOP, 1.2, f"הציר מתייצב לאט ({settle * 1000:.0f}ms" + (f" עד שהוא בתוך TR" if tr else "")
                             + ") ובלי תנודה: יש מקום להעלות KP." + stop_note)
    if abs(mv.final_error) > (tr if tr else 2 * mv.tolerance) and not (wobbles and slow):
        add("KI", STOP, 1.25, f"נשארת שגיאת מיקום של {mv.final_error:.0f} ספירות בעמידה: מעלים KI." + stop_note)


SENSOR_GAIN_TOL = 0.02    # 98%-102%
SENSOR_MIN_CORR = 0.99
SENSOR_MAX_NOISE = 5.0    # % of the speed
SENSOR_MAX_OFFSET = 2.0   # % of the reading at the top speed


OFFSET_MIN_STEPS = 2       # a smaller offset is A/D quantization: ignored
OFFSET_MIN_SPEED = 0.01    # ... and so is one worth under 1% of the top speed once the gain is right


def offset_matters(gains: dict, still: float, ratio: float, top_speed: float) -> bool:
    """Is the standstill reading big enough to fix before AG? (1 A/D step on a badly scaled tacho is not.)"""
    ag, af = gains.get("AG"), gains.get("AF")
    if ag in (None, 0) or af is None:
        return abs(still) > 2
    steps = abs(still / (ag * 2.0 ** -af))
    speed_err = abs(still * (ratio or 1.0))          # what the offset becomes in counts/s after the gain fix
    return steps >= OFFSET_MIN_STEPS and (top_speed <= 0 or speed_err >= OFFSET_MIN_SPEED * top_speed)


def zero_offset_change(gains: dict, still: float) -> Change | None:
    """Step 1a: AS so the sensor reads 0 while the axis stands. The reading is (input - AS) x AG x 2^-AF, so
    the input offset in A/D steps is still / (AG x 2^-AF)."""
    ag, af, as_ = gains.get("AG"), gains.get("AF"), gains.get("AS")
    if ag in (None, 0) or af is None or as_ is None:
        return None
    step = ag * 2.0 ** -af
    steps = still / step
    if abs(steps) < 1.0:          # under one A/D step the reading only flickers: AS stays (no 2028 <-> 2029)
        return None
    delta = int(round(steps))
    return Change("AS", as_, (as_ + delta) / as_ if as_ else 1.0,
                  f"כשהציר עומד, הטאכו קורא {still:+.0f} במקום 0 (בערך {abs(delta)} צעדים של הכניסה האנלוגית). "
                  f"משנים את AS מ-{as_} ל-{as_ + delta}. אחר כך בודקים ב-SC-Shell (Analog In) שכשהציר עומד AI מראה 0, "
                  f"ואם לא, מזיזים את AS עוד צעד עד ש-AI=0. רק אחרי זה מקליטים שוב ומכיילים את AG.",
                  (), {"AS": as_ + delta})


TACHO_OFF = "מצב טאכו כבוי"


def tacho_mode_off(mode: str, gains: dict, adv: Advice) -> bool:
    """Step 0 in PIV: the velocity loop must use the tacho at all (CG bit 9). Returns True when it does not."""
    cg = gains.get("CG")
    if mode != "PIV" or cg is None or cg >> CG_TACHO_BIT & 1:
        return False
    new = cg | 1 << CG_TACHO_BIT
    adv.warnings.insert(0, f"{TACHO_OFF}: ב-CG={cg} לא מסומן \"Use Analog Input (AI) as Velocity Feedback (Tacho Mode)\" "
                           f"(ביט {CG_TACHO_BIT}). לולאת המהירות עובדת עכשיו לפי האנקודר ולא לפי הטאכו, ולכן כיול AS / AG "
                           f"לא משנה כלום. קודם מדליקים מצב טאכו, ורק אז מכיילים.")
    adv.changes.append(Change("CG", cg, new / cg if cg else 1.0,
                              f"מדליקים מצב טאכו: CG מ-{cg} ל-{new} (מוסיפים את ביט {CG_TACHO_BIT}). אפשר גם ב-SC-Shell: "
                              f"Configuration, לסמן \"Use Analog Input (AI) as Velocity Feedback (Tacho Mode)\". עושים "
                              f"את זה עם מנוע כבוי (MO=0), במהירות נמוכה אחר כך ועם יד על לחצן החירום, ומקליטים שוב.",
                              (), {"CG": new}))
    adv.findings.append("שלב 1 (הטאכו) ושלב 2 (הלולאה) לא נבדקו: מצב טאכו כבוי.")
    adv.status = "change"
    return True


def _sensor_checks(tm, gains: dict, adv: Advice) -> bool:
    """All the speed-sensor checks; returns True when anything is not OK (then nothing else is advised).
    Order: 1a zero offset (AI = 0 at standstill, by AS) -> 1b gain and sign (AG) -> match, noise."""
    bad = False
    r = tm.ratio or (1.0 / tm.gain if tm.gain else 0.0)
    sides = ", ".join(f"{name} {v:.3f}" for name, v in (("קדימה", tm.ratio_pos), ("אחורה", tm.ratio_neg)) if v)
    adv.findings.append(f"יחס מהירות האנקודר לטאכו (Veldt / AnlgInp) בזמן תנועה = {r:.3f}"
                        + (f" ({sides})" if sides else "")
                        + f". צריך להיות 1.000 (התאמה {tm.correlation:.5f}, רעש {tm.residual_pct:.2f}%, "
                          f"השהיה {tm.lag_samples} דגימות)")
    meas = 1.0 / r if r else tm.gain      # sensor / encoder, as the rest of the checks use it
    # 1a: the reading at standstill must be 0 before AG can be calibrated
    if tm.still_offset is not None and not offset_matters(gains, tm.still_offset, r, tm.top_speed):
        adv.findings.append(f"✔ אופסט הטאכו קטן מכדי להשפיע (קריאה של {tm.still_offset:+.1f} בעמידה, פחות משני צעדים של "
                            "הכניסה האנלוגית או פחות מ-1% מהמהירות): מתעלמים ממנו ועוברים להגבר.")
    elif tm.still_offset is not None:
        zc = zero_offset_change(gains, tm.still_offset)
        step = abs(gains["AG"] * 2.0 ** -gains["AF"]) if gains.get("AG") and gains.get("AF") is not None else None
        if zc is not None or (step is None and abs(tm.still_offset) > 2):
            adv.warnings.insert(0, f"האופסט של הטאכו לא מאופס: כשהציר עומד הוא קורא {tm.still_offset:+.0f} במקום 0. "
                                   "קודם מאפסים אותו (AI=0 כשהציר עומד, בעזרת AS), ורק אחר כך מכיילים את AG: "
                                   "עם אופסט ההגבר לא יתכייל לעולם.")
            if zc is not None:
                adv.changes.append(zc)
            else:
                adv.findings.append("כדי לחשב AS חדש טען את קובץ ה-PRM (צריך AS, AG ו-AF). בינתיים: ב-SC-Shell, "
                                    "Analog In, משנים את AS עד ש-AI מראה 0 כשהציר עומד.")
            return True
        adv.findings.append(f"✔ אופסט הטאכו מאופס: כשהציר עומד הוא קורא {tm.still_offset:+.1f}.")
    elif tm.offset_manual:
        adv.findings.append("✔ אופסט הטאכו סומן כמאופס ידנית (AI=0 ב-SC-Shell), ולכן הוא לא נבדק מההקלטה.")
    else:
        adv.findings.append("בהקלטה אין עמידה רציפה של חצי שנייה לפחות, ולכן אופסט הטאכו לא נבדק ממנה. בודקים "
                            "ב-SC-Shell (Analog In) ש-AI מראה 0 כשהציר עומד, ומסמנים \"האופסט אופס ידנית\".")
    if meas < 0:
        bad = True
        adv.warnings.insert(0, "חיישן המהירות (הטאכו) לא מכויל: הסימן שלו הפוך לאנקודר. צריך להפוך את סימן AG "
                               "(או את החיווט) לפני כל דבר אחר.")
        if gains.get("AG") is not None:
            ch = sensor_change(gains, meas)
            ch.targets["AG"] = -ch.targets["AG"]        # flip the sign (and fix the size, if needed)
            ch.reason = "הסימן של הטאכו הפוך לאנקודר: הופכים את סימן AG. " + ch.reason
            adv.changes.append(ch)
    err = abs(abs(meas) - 1.0)
    if err > SENSOR_GAIN_TOL:
        bad = True
        if meas >= 0:
            adv.warnings.insert(0, sensor_warning(meas))
            if gains.get("AG") is not None:
                adv.changes.append(sensor_change(gains, meas))
            else:
                adv.findings.append("כדי לחשב AG חדש טען את קובץ ה-PRM.")
    else:
        adv.findings.append(f"✔ ההגבר של הטאכו טוב: הפרש {err * 100:.2f}% (היעד: פחות מ-2%).")
    if abs(tm.correlation) < SENSOR_MIN_CORR:
        bad = True
        adv.findings.append(f"✘ ההתאמה בין הטאכו לאנקודר חלשה ({tm.correlation:.4f}, צריך לפחות {SENSOR_MIN_CORR}): "
                            "בודקים חיווט, הארקה ורעש בטאכו לפני כל דבר אחר.")
    if tm.residual_pct > SENSOR_MAX_NOISE:
        bad = True
        adv.findings.append(f"✘ רעש גבוה בטאכו ({tm.residual_pct:.1f}%, צריך פחות מ-{SENSOR_MAX_NOISE:.0f}%): "
                            "בודקים חיווט, הארקה ומיסוך של הטאכו.")
    if not bad:
        adv.findings.append("✔ הטאכו תקין לגמרי (אופסט, הגבר, סימן, התאמה ורעש). עוברים לשלב 2.")
    return bad


def no_tacho_cg(gains: dict, adv: Advice) -> None:
    """A rotator without a tacho must not have the velocity loop on the analog input (CG bit 9)."""
    cg = gains.get("CG")
    if cg is None or not cg >> CG_TACHO_BIT & 1:
        return
    new = cg & ~(1 << CG_TACHO_BIT)
    adv.warnings.insert(0, f"{NO_TACHO_CG} (CG={cg}, ביט {CG_TACHO_BIT}: \"Use Analog Input (AI) as Velocity Feedback\"), "
                           "אבל המסובב מסומן \"בלי טאכו\". בודקים ב-SC-Shell, Configuration: אם הסימון דולק ואין טאכו, "
                           "לולאת המהירות עובדת לפי כניסה אנלוגית ריקה. מכבים אותו (עם מנוע כבוי, MO=0), "
                           f"כלומר CG={new}. אם ב-Configuration הוא לא מסומן, הקריאה שלי של CG שגויה: תגיד לי ואתקן.")


def _full(mode: str, gains: dict, an: Analysis, adv: Advice, no_tacho: bool = False) -> Advice:
    """Speed sensor first (the velocity loop runs on it), then the position loop."""
    g = lambda k: gains.get(k)  # noqa: E731
    if no_tacho:
        no_tacho_cg(gains, adv)
    elif tacho_mode_off(mode, gains, adv):
        return adv
    sensor_bad = False
    if not no_tacho:
        adv.findings.append("שלב 1: חיישן המהירות (טאכו) מול האנקודר")
    tm = an.tacho
    if no_tacho:
        adv.findings.append("מסובב בלי טאכו: אין שלב 1. לולאת המהירות עובדת לפי האנקודר, ועוברים ישר ללולאה.")
    elif tm and tm.ok:
        sensor_bad = _sensor_checks(tm, gains, adv)
    elif mode == "PIV":
        sensor_bad = True
        adv.warnings.insert(0, "חיישן המהירות (הטאכו) לא נבדק: אין בהקלטה כניסה אנלוגית (Analog Input) או מהירות "
                               "אנקודר. ב-PIV לולאת המהירות עובדת לפי הטאכו, ולכן קודם מקליטים גם Analog Input "
                               "ובודקים אותו.")
    else:
        adv.findings.append("ב-PID אין חיישן מהירות, ולכן שלב 1 לא נדרש.")
    if sensor_bad:
        adv.findings.append("שלב 2 (לולאת הבקרה: KP / KI / KD) לא נבדק. עוברים אליו רק כשהטאכו תקין לגמרי: "
                            "קודם מתקנים את הטאכו, מקליטים שוב, ורק אז ממשיכים.")
        adv.status = "change" if adv.changes else "stop"
        return adv

    adv.findings.append("שלב 2: לולאת הבקרה")
    cmd = an.command
    if cmd and cmd.ok:
        adv.findings.append(f"פקודת הדרייבר: שיא {cmd.peak:.0f}, רוויה {cmd.saturated_pct:.1f}%, רעש {cmd.noise_ratio:.2f}")
    loop = Advice()
    loop_add = lambda p, sets, f, why: loop.changes.append(gain_change(gains, p, sets, f, why))  # noqa: E731
    if cmd and cmd.ok and cmd.saturated_pct > 2:
        adv.findings.append("הפקודה למנוע ברוויה: הקטן מהירות או תאוצה והקלט שוב לפני שינוי כיול.")
    else:
        if an.move and an.move.ok:
            _move_advice(an.move, loop, loop_add, cmd)
        elif an.step and an.step.ok:
            sub = advise(mode, "position_step", gains, Analysis(step=an.step))
            loop.findings += sub.findings
            loop.changes += sub.changes
        else:
            loop.findings.append("אין בהקלטה שגיאת מיקום או מיקום רצוי, ולכן הלולאה לא נבדקה.")
        if not loop.changes and not loop.meets_spec and cmd and cmd.ok and cmd.noise_ratio > 0.15:
            loop_add("KD", ALL, 0.8, "פקודת הדרייבר רועשת: בדרך כלל KD גבוה מדי.")
        adv.meets_spec = loop.meets_spec
    adv.findings += loop.findings
    adv.changes += loop.changes
    if not loop.changes and an.move and an.move.ok and not loop.meets_spec:
        adv.findings.append("הלולאה נראית טובה. אין צורך לשנות.")
    adv.status = "change" if adv.changes else "ok"
    return adv


BACKLASH_LIMIT_DEG = 0.05


def apply_backlash(adv: Advice, bl, limit_deg: float = BACKLASH_LIMIT_DEG) -> None:
    """Report, as averages over all torque reversals: the lost motion between motor and load (backlash + the elastic
    twist of the drive under the torque) and the dead zone. With the same motion and torque the elastic part is the
    same, so a change of the lost motion between recordings is a change of the backlash. The dead zone, or the lost
    motion of a slow, low-acceleration test, is the backlash on its own."""
    if bl is None or not bl.ok:
        return
    n = len(bl.travels)
    if not bl.counts_per_deg:
        adv.findings.insert(0, f"משחק (backlash): איבוד תנועה ממוצע {bl.windup_mean:.0f} ספירות מתוך {n} היפוכי מומנט. "
                               "כדי להמיר למעלות ולהשוות ל-0.05° צריך PA[43] ב-PRM.")
        return
    lost, dead = bl.deg(bl.windup_mean), bl.deg(bl.mean)
    sides = [(name, bl.windup_mean_dir(d)) for name, d in (("קדימה", 1), ("אחורה", -1))]
    sides_txt = ", ".join(f"{nm} {bl.deg(v):.4f}°" for nm, v in sides if v is not None)
    over = dead > limit_deg
    mark = "✘" if over else "✔"
    adv.findings.insert(0, (
        f"{mark} משחק (backlash), ממוצע על {n} היפוכי מומנט: שטח מת {dead:.4f}° (המנוע זז והעומס עוד לא), "
        f"ואיבוד תנועה בין המנוע לעומס {lost:.4f}° ({sides_txt}). מותר {limit_deg:g}°. איבוד התנועה כולל גם את "
        "הגמישות של התמסורת תחת המומנט: באותה תנועה (אותה תאוצה) הגמישות זהה, ולכן השינוי שלו בין הקלטות הוא השינוי "
        "במשחק. " + ("למשחק נקי, במעלות: בדיקת הדחיפה ביד עם מנוע כבוי (ראה למטה)."
                      if getattr(bl, "friction_bound", False) else
                      "למשחק נקי, במעלות, עושים את בדיקת המשחק האיטית (תאוצה נמוכה): שם הגמישות קטנה.")))
    if over:
        adv.warnings.insert(0, f"{BACKLASH_ALERT}: שטח מת ממוצע {dead:.4f}° (מותר {limit_deg:g}°). זו בעיה מכנית (תמסורת, גיר, "
                               "צימוד): הגברים לא יתקנו אותה. בודקים את המכניקה.")
    elif lost > limit_deg and getattr(bl, "friction_bound", False):
        acc = float(np.median(bl.accel_cmd))
        cru = float(np.median(bl.cruise_cmd))
        adv.findings.insert(1, f"איבוד התנועה הממוצע ({lost:.4f}°) גדול מ-{limit_deg:g}°, אבל השטח המת קטן ({dead:.4f}°). בציר "
                               f"הזה המומנט אחרי ההיפוך הוא בעיקר חיכוך: הפקודה בהאצה ({acc:.0f}) כמעט כמו בנסיעה במהירות "
                               f"קבועה ({cru:.0f}). לכן התמסורת מתפתלת בערך באותה מידה גם בתנועה איטית, ותנועה איטית לא "
                               "תפריד את המשחק מהגמישות. את המשחק עצמו מודדים בבדיקת הדחיפה ביד: מנוע כבוי (MO=0), "
                               "דוחפים מצד לצד, והתוכנה מודדת (\"בדיקת משחק: מנוע כבוי, דחיפה ביד\" בעזרה).")
    elif lost > limit_deg:
        adv.findings.insert(1, f"איבוד התנועה הממוצע ({lost:.4f}°) גדול מ-{limit_deg:g}°, אבל השטח המת קטן: רוב איבוד התנועה "
                               "הוא כנראה גמישות תחת מומנט התאוצה. כדי לדעת כמה ממנו משחק, עושים את בדיקת המשחק האיטית "
                               "(הכפתור הכחול \"ההקלטה הסטנדרטית\", סעיף 4) או, הכי מדויק, את בדיקת הדחיפה ביד עם מנוע כבוי.")


BACKLASH_ALERT = "משחק גדול מהמותר"


def push_advice(pm, limit_deg: float = BACKLASH_LIMIT_DEG, warnings: list | None = None,
                motor_on: bool = False, no_tacho: bool = False) -> Advice:
    """The hand-push test (motor off): the gap the load crosses while the motor stands still, per push."""
    adv = Advice(warnings=list(warnings or []))
    if motor_on:
        adv.warnings.append("פקודת הדרייבר בהקלטה לא אפס: נראה שהמנוע לא היה כבוי. בבדיקת דחיפה ביד מכבים את המנוע "
                            "(MO=0), אחרת הבקר מחזיק את הציר והמדידה לא נכונה.")
    if pm is None or not pm.ok:
        adv.status = "stop"
        adv.findings.append("לא נמצאו דחיפות בהקלטה. דוחפים את הסלייד ביד לצד אחד עד שהוא נעצר, ואז לצד השני, 4-5 "
                            "פעמים, בזמן שההקלטה רצה (עם Position ו-Analog Input).")
        return adv
    n = len(pm.swings)
    if not pm.counts_per_deg:
        adv.findings.append(f"משחק בדחיפה ביד: ממוצע {pm.mean:.0f} ספירות, הגדול ביותר {pm.max:.0f} ספירות ({n} דחיפות). "
                            "כדי להמיר למעלות ולהשוות ל-0.05° צריך PA[43] ב-PRM.")
        return adv
    worst, mean = pm.deg(pm.max), pm.deg(pm.mean)
    over = worst > limit_deg
    each = ", ".join(f"{pm.deg(s):.4f}°" for s in pm.swings)
    adv.findings.append(f"{'✘' if over else '✔'} משחק בדחיפה ביד: הגדול ביותר {worst:.4f}°, ממוצע {mean:.4f}° "
                        f"({pm.max:.0f} / {pm.mean:.0f} ספירות). מותר {limit_deg:g}°.")
    adv.findings.append(f"כל דחיפה ({n}): {each}.")
    if pm.has_tacho and pm.motor_moved_pct > 1:
        adv.findings.append(f"המנוע הסתובב בחלק מהדחיפות ({pm.motor_moved_pct:.0f}% מתנועת העומס): את התנועה בזמן שהמנוע "
                            "הסתובב לא ספרתי, כי היא לא משחק. אם זה הרבה, דוחפים בעדינות רק עד שמרגישים את הקצה.")
    if not pm.has_tacho and no_tacho:
        adv.findings.append("מסובב בלי טאכו: אי אפשר לראות אם המנוע נגרר, ולכן נמדדת כל תנועת העומס בין שני הקצוות. "
                            "דוחפים בעדינות, רק עד שמרגישים את הקצה של המשחק, כדי שהמנוע לא יסתובב.")
    elif not pm.has_tacho:
        adv.warnings.append("אין בהקלטה את חיישן המהירות (Analog Input), ולכן אי אפשר לדעת אם המנוע נגרר בדחיפה. "
                            "המדידה היא כל תנועת העומס, וזה עלול להיות יותר מהמשחק. מוסיפים Analog Input להקלטה.")
    if n < 3:
        adv.warnings.append(f"נמצאו רק {n} דחיפות. לתוצאה אמינה דוחפים 4-5 פעמים לכל צד.")
    if over:
        adv.status = "stop"
        adv.warnings.insert(0, f"{BACKLASH_ALERT}: בדחיפה ביד {worst:.4f}° (מותר {limit_deg:g}°). זו בעיה מכנית (תמסורת, "
                               "גיר, צימוד): בודקים את המכניקה. הגברים לא יתקנו אותה.")
    else:
        adv.meets_spec = True
    return adv
