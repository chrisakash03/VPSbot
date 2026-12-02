from vpsbot.reminders.text_normalize import normalize_reminder_text


def test_tmr_slang_becomes_tomorrow():
    assert (
        normalize_reminder_text("moisturise hands before sleeping tmr at 1am")
        == "moisturise hands before sleeping tomorrow at 1am"
    )
    assert normalize_reminder_text("tmrw 9pm") == "tomorrow 9pm"


def test_schedule_weekday_abbreviations_expand():
    assert normalize_reminder_text("this sat 10am print docs") == "this saturday 10am print docs"
    assert normalize_reminder_text("every fri at 8pm") == "every friday at 8pm"
    assert normalize_reminder_text("10am on sun") == "10am on sunday"


def test_ordinary_sun_is_not_a_weekday():
    assert normalize_reminder_text("apply sun cream at 8am") == "apply sun cream at 8am"


def test_strip_duplicate_r_prefix():
    assert (
        normalize_reminder_text("/r collect parcel at 6pm")
        == "collect parcel at 6pm"
    )
    assert (
        normalize_reminder_text("/r@kyloreminderbot /r collect parcel")
        == "collect parcel"
    )
