from vpsbot.bot.handlers.start import help_text


def test_help_examples_are_single_line_copy_blocks():
    text = help_text()
    examples = [
        "/r remind me tomorrow at 5pm",
        "/r remind me tomorrow at 5pm /pm",
        "/r tomorrow 11am, 12pm, 1pm schedule telegram messages, draft emails and update nadya",
        "/r schedule telegram messages, draft emails and update nadya tomorrow 11am, 12pm, 1pm",
        "/r do this 3pm, tomorrow 5pm, next wednesday 8pm, 11pm",
        "/r every day at 9am",
        "/r every monday at 8pm",
        "/r every monday and wednesday at 9pm",
        "/r gym twice a week on tuesdays 6pm and thursdays 8pm",
        "/r every tue 6pm and thu 8pm",
        "/r look for internships fortnightly at 9pm",
        "/r look for internships fortnightly from 1 January 2027 9pm",
        "/r every day at 9am for 3 times",
        "/r every 2 days at 8pm for 2 weeks",
        "/r call home at 8pm /sgt",
        "/timezone",
        "/list",
        "/cancel",
    ]
    assert "```" not in text
    for example in examples:
        assert f"`{example}`" in text
