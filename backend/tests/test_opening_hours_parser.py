from app.utils.opening_hours_parser import (
    UNKNOWN_TIME_SENTINEL,
    parse_osm_opening_hours,
    parse_time_to_minutes,
)


def test_parse_time_to_minutes():
    assert parse_time_to_minutes("00:00") == 0
    assert parse_time_to_minutes("08:30") == 510
    assert parse_time_to_minutes("12:00") == 720
    assert parse_time_to_minutes("23:45") == 1425
    assert parse_time_to_minutes("sunrise") == 390
    assert parse_time_to_minutes("sunset") == 1140


def test_parse_none_and_empty():
    res1 = parse_osm_opening_hours(None)
    assert res1.open_time_mins_by_day == [UNKNOWN_TIME_SENTINEL] * 7
    assert res1.close_time_mins_by_day == [UNKNOWN_TIME_SENTINEL] * 7
    assert res1.hours_known is False
    assert res1.has_split_hours is False

    res2 = parse_osm_opening_hours("")
    assert res2.open_time_mins_by_day == [-2] * 7
    assert res2.close_time_mins_by_day == [-2] * 7
    assert res2.hours_known is False


def test_parse_24_7():
    res = parse_osm_opening_hours("24/7")
    assert res.open_time_mins_by_day == [0] * 7
    assert res.close_time_mins_by_day == [1440] * 7
    assert res.hours_known is True
    assert res.has_split_hours is False


def test_parse_simple_time_range():
    res = parse_osm_opening_hours("10:00-20:00")
    assert res.open_time_mins_by_day == [600] * 7
    assert res.close_time_mins_by_day == [1200] * 7
    assert res.hours_known is True
    assert res.has_split_hours is False


def test_parse_split_lunch_and_dinner_hours():
    # Spanish restaurant split schedule: lunch 13:00-16:30 and dinner 20:00-23:45
    schedule_str = "Mo-Su 13:00-16:30, 20:00-23:45"
    res = parse_osm_opening_hours(schedule_str)
    assert res.hours_known is True
    assert res.has_split_hours is True

    # 13:00 is 780, 16:30 is 990; 20:00 is 1200, 23:45 is 1425
    for day in range(7):
        assert len(res.daily_windows[day]) == 2
        assert res.daily_windows[day][0] == (780, 990)
        assert res.daily_windows[day][1] == (1200, 1425)
        # Outer bounds
        assert res.open_time_mins_by_day[day] == 780
        assert res.close_time_mins_by_day[day] == 1425


def test_parse_midnight_crossing_normalization():
    # Nightlife / bar: 20:00 to 02:00
    res = parse_osm_opening_hours("20:00-02:00")
    assert res.open_time_mins_by_day == [1200] * 7
    assert res.close_time_mins_by_day == [1560] * 7
    for o, c in zip(res.open_time_mins_by_day, res.close_time_mins_by_day):
        assert c >= o, f"Expected closing ({c}) >= opening ({o})"


def test_parse_multi_day_rules():
    schedule_str = "Mo-Fr 09:30-18:00; Sa 09:30-18:30; Su 13:30-18:30"
    res = parse_osm_opening_hours(schedule_str)

    # Mo (0) to Fr (4): 09:30 to 18:00 (570 to 1080)
    for day in range(5):
        assert res.open_time_mins_by_day[day] == 570
        assert res.close_time_mins_by_day[day] == 1080

    # Sa (5): 09:30 to 18:30 (570 to 1110)
    assert res.open_time_mins_by_day[5] == 570
    assert res.close_time_mins_by_day[5] == 1110

    # Su (6): 13:30 to 18:30 (810 to 1110)
    assert res.open_time_mins_by_day[6] == 810
    assert res.close_time_mins_by_day[6] == 1110


def test_parse_explicit_closed_day():
    # Museum closed on Monday: Tu-Su 10:00-18:00; Mo off
    schedule_str = "Tu-Su 10:00-18:00; Mo off"
    res = parse_osm_opening_hours(schedule_str)

    assert res.open_time_mins_by_day[0] == -1
    assert res.close_time_mins_by_day[0] == -1

    for day in range(1, 7):
        assert res.open_time_mins_by_day[day] == 600
        assert res.close_time_mins_by_day[day] == 1080


def test_parse_comma_separated_day_ranges_with_holiday_exclusions():
    # Western Art Museum: Su,Tu-Th 09:30-17:30;Fr-Sa 09:30-20:00;Mo off;Dec 28-Jan 01 off
    schedule_str = "Su,Tu-Th 09:30-17:30;Fr-Sa 09:30-20:00;Mo off;Dec 28-Jan 01 off"
    res = parse_osm_opening_hours(schedule_str)

    assert res.hours_known is True
    # Mo (0) is closed
    assert res.open_time_mins_by_day[0] == -1
    assert res.daily_windows[0] == []

    # Tu (1), We (2), Th (3) are 09:30 to 17:30 (570 to 1050)
    for day in [1, 2, 3]:
        assert res.open_time_mins_by_day[day] == 570
        assert res.close_time_mins_by_day[day] == 1050
        assert res.daily_windows[day] == [(570, 1050)]

    # Fr (4), Sa (5) are 09:30 to 20:00 (570 to 1200)
    for day in [4, 5]:
        assert res.open_time_mins_by_day[day] == 570
        assert res.close_time_mins_by_day[day] == 1200
        assert res.daily_windows[day] == [(570, 1200)]

    # Su (6) is 09:30 to 17:30 (570 to 1050)
    assert res.open_time_mins_by_day[6] == 570
    assert res.close_time_mins_by_day[6] == 1050
    assert res.daily_windows[6] == [(570, 1050)]


def test_parse_overlapping_and_seasonal_hours():
    # Multi-rule or seasonal schedule where hours overlap (e.g. 10:00-21:00, 10:00-20:00, 10:00-18:00)
    schedule_str = "Sa,Su 10:00-21:00; Sa,Su 10:00-20:00; Sa,Su 10:00-18:00; Mo-Fr off"
    res = parse_osm_opening_hours(schedule_str)

    assert res.hours_known is True
    for day in range(5):
        assert res.open_time_mins_by_day[day] == -1
        assert res.daily_windows[day] == []

    # Saturday (5) and Sunday (6) should merge into single 10:00-21:00 window (600 to 1260)
    for day in [5, 6]:
        assert res.open_time_mins_by_day[day] == 600
        assert res.close_time_mins_by_day[day] == 1260
        assert res.daily_windows[day] == [(600, 1260)]


def test_parse_off_substring_and_quoted_comments_do_not_mark_closed():
    res_coffee = parse_osm_opening_hours('Mo-Fr 08:00-18:00 "coffee bar"')
    assert res_coffee.hours_known is True
    for day in range(5):
        assert res_coffee.open_time_mins_by_day[day] == 480
        assert res_coffee.close_time_mins_by_day[day] == 1080

    res_office = parse_osm_opening_hours("Mo-Fr 09:00-17:00 ticket office")
    assert res_office.hours_known is True
    for day in range(5):
        assert res_office.open_time_mins_by_day[day] == 540
        assert res_office.close_time_mins_by_day[day] == 1020

    res_comment = parse_osm_opening_hours('Mo-Fr 09:00-17:00 "off season"')
    assert res_comment.hours_known is True
    for day in range(5):
        assert res_comment.open_time_mins_by_day[day] == 540
        assert res_comment.close_time_mins_by_day[day] == 1020


def test_parse_later_rule_reopens_previously_closed_day():
    res_sat = parse_osm_opening_hours("Mo-Su off; Sa 10:00-14:00")
    assert res_sat.hours_known is True
    for day in [0, 1, 2, 3, 4, 6]:
        assert res_sat.open_time_mins_by_day[day] == -1
        assert res_sat.close_time_mins_by_day[day] == -1
        assert res_sat.daily_windows[day] == []
    assert res_sat.open_time_mins_by_day[5] == 600
    assert res_sat.close_time_mins_by_day[5] == 840
    assert res_sat.daily_windows[5] == [(600, 840)]

    res_sun = parse_osm_opening_hours("Mo-Fr 09:00-17:00; Sa-Su off; Su 10:00-12:00")
    assert res_sun.hours_known is True
    assert res_sun.open_time_mins_by_day[5] == -1
    assert res_sun.close_time_mins_by_day[5] == -1
    assert res_sun.daily_windows[5] == []
    assert res_sun.open_time_mins_by_day[6] == 600
    assert res_sun.close_time_mins_by_day[6] == 720
    assert res_sun.daily_windows[6] == [(600, 720)]


def test_parse_month_or_holiday_rule_does_not_reopen_closed_days():
    res_ph = parse_osm_opening_hours("Mo-Fr 09:00-17:00; Sa-Su off; PH 10:00-14:00")
    assert res_ph.open_time_mins_by_day[5:] == [-1, -1]
    assert res_ph.daily_windows[5] == []
    assert res_ph.daily_windows[6] == []

    res_dec = parse_osm_opening_hours("Tu-Su 10:00-18:00; Mo off; Dec 24 10:00-14:00")
    assert res_dec.open_time_mins_by_day[0] == -1
    assert res_dec.daily_windows[0] == []
