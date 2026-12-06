"""Throttle-backlog forecasting (2026-12-06): the log-only helpers behind `[THROTTLE-FORECAST]` and the
CYCLE-SUMMARY arrivals note.

Background: after the FTS5 outage the first catch-up cycle logged `backlog=806` over a 56-minute cycle,
and the very next cycle found 66,733 overdue clans. The existing counters are start-of-cycle snapshots
and could neither predict that nor say where it came from.
"""
# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import re

from clashcontrol import throttle_forecast as tf
from clashcontrol.cache_manager import CACHE


class TestArrivals:
    def test_counts_clans_due_within_the_window(self):
        upcoming = [10.0, 600.0, 3600.0, 3601.0, 7200.0, 20000.0]
        assert tf.arrivals_during(upcoming, 3600) == 3  # boundary inclusive
        assert tf.arrivals_during(upcoming, 7200) == 5
        assert tf.arrivals_during(upcoming, 100000) == 6

    def test_empty_or_zero_window(self):
        assert tf.arrivals_during([], 3600) == 0
        assert tf.arrivals_during([5.0], 0) == 0
        assert tf.arrivals_during([5.0], -1) == 0


class TestEstimateDrain:
    def test_nothing_deferred(self):
        assert tf.estimate_drain(0, 5000, 0, 600) == (0, 0.0, True)

    def test_simple_drain_without_arrivals(self):
        cycles, minutes, draining = tf.estimate_drain(48102, 5000, 0, 450, pause_s=30)
        assert draining and cycles == 10  # ceil(48102 / 5000)
        assert minutes == 10 * 480 / 60

    def test_arrivals_slow_the_drain(self):
        # 6,000 clans due in the next 2 h, 600+30 s per cycle -> 6000*630/7200 = 525 arrive per cycle
        cycles, _, draining = tf.estimate_drain(10000, 5000, 6000, 600)
        assert draining and cycles == 3  # ceil(10000 / 4475)

    def test_not_draining_when_arrivals_match_the_cap(self):
        cycles, minutes, draining = tf.estimate_drain(10000, 5000, 100000, 600)
        assert draining is False and cycles is None and minutes is None

    def test_unknown_cycle_length_gives_cycles_only(self):
        cycles, minutes, draining = tf.estimate_drain(12000, 5000, 3000, None)
        assert draining and cycles == 3 and minutes is None


class TestFormatForecast:
    def _reasons(self, **kw):
        r = tf.new_reason_counter()
        r.update(kw)
        return r

    def test_breakdown_upcoming_and_eta(self):
        upcoming = [100.0] * 200 + [5000.0] * 300 + [20000.0] * 500
        text = tf.format_forecast(66733, self._reasons(due_22h=20000, war_ended=46733), 61733, 5000, upcoming, 450)
        assert "overdue 66,733" in text
        assert "20,000 past 22h re-check" in text and "46,733 forced by war_ended metadata" in text
        assert "+200 in 1h, +500 in 2h, +1,000 in 6h" in text
        assert "est. drain ~13 cycle(s)" in text and "at 450s/cycle" in text

    def test_zero_reasons_are_omitted(self):
        text = tf.format_forecast(10, self._reasons(due_22h=10), 0, 5000, [], None)
        assert "never updated" not in text and "war_ended" not in text and "est. drain" not in text

    def test_not_draining_is_called_out(self):
        text = tf.format_forecast(80000, self._reasons(due_22h=80000), 75000, 5000, [1.0] * 60000, 600)
        assert "NOT draining" in text

    def test_unknown_cycle_length_is_stated(self):
        text = tf.format_forecast(9000, self._reasons(due_22h=9000), 4000, 5000, [], None)
        assert "cycle length unknown yet" in text


class TestSummarySuffix:
    def test_empty_when_nothing_arrived(self):
        assert tf.format_summary_suffix(0, 3390) == ""

    def test_names_the_clans_and_the_cycle_length(self):
        assert tf.format_summary_suffix(7312, 3390.8) == " (+~7,312 more became due during this 56.5 min cycle)"

    def test_cycle_summary_line_carries_the_suffix(self):
        stats = {"throttle_backlog": 806, "throttle_arrived": 7312, "throttle_arrived_window_s": 3390}
        lines = CACHE._format_stats_log_lines(stats, "[CYCLE-SUMMARY]")
        throttle = [l for l in lines if "Throttle" in l][0]
        assert throttle.startswith("[CYCLE-SUMMARY]   Throttle       : backlog=806")
        assert "+~7,312 more became due" in throttle

    def test_lifetime_summary_is_unchanged(self):
        lines = CACHE._format_stats_log_lines({"throttle_backlog": 5}, "[LIFETIME]")
        assert [l for l in lines if "Throttle" in l] == ["[LIFETIME]   Throttle       : backlog=5"]


class TestWiring:
    SRC = open("ClashControl.py", encoding="utf-8").read()

    def test_existing_throttle_line_keeps_the_format_the_admin_parser_needs(self):
        """/admin stats parses `[THROTTLE] ... (deferred N to next cycle)`; the forecast is a SEPARATE line."""
        admin = open("clashcontrol/QBdiscocmdshelper_admin_command.py", encoding="utf-8").read()
        assert r"\[THROTTLE\].*\(deferred (\d+) to next cycle\)" in admin
        assert '(deferred {deferred} to next cycle)"' in self.SRC
        pattern = re.compile(r"\[THROTTLE\].*\(deferred (\d+) to next cycle\)")
        assert pattern.search("[THROTTLE] Capped generic inactive clans from 66733 to 5000 + 5818 war-critical exempt (deferred 61733 to next cycle)")

    def test_every_overdue_path_is_counted(self):
        for key in ("never_updated", "due_22h", "war_ended", "parse_error"):
            assert f"_overdue_by_reason['{key}'] += 1" in self.SRC, key

    def test_cycle_end_records_arrivals_and_remembers_cycle_length(self):
        assert 'CACHE.cycle_stats["throttle_arrived"]' in self.SRC
        assert "CACHE.last_cycle_seconds = _cycle_elapsed" in self.SRC

    def test_cap_is_unchanged(self):
        """Log-only change: the measured 5000 cap must stay as it was."""
        assert "_MAX_INACTIVE_PER_CYCLE = 5000" in self.SRC
