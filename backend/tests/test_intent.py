"""Phase 4.1: telling a request for an operation apart from everything that only mentions one."""

from __future__ import annotations

import pytest

from zoro.intelligence.intent import Intent, classify

I = Intent  # noqa: E741


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        # The examples this milestone was specified with
        ("What time is it?", I.QUESTION),
        ("Can you open Chrome?", I.ACTION),
        ("How do I open Chrome?", I.EXPLANATION),
        ("Did you open Chrome?", I.STATUS_QUERY),
        ("Don't delete that file", I.CONVERSATION),
        # Questions and look-ups, including ones that read-only tools answer
        ("what day is it", I.QUESTION),
        ("How much battery is left?", I.QUESTION),
        ("Show me my system status", I.QUESTION),
        ("Check the CPU usage", I.QUESTION),
        ("Why is my computer slow?", I.QUESTION),
        ("What happens if I delete a system file?", I.QUESTION),
        ("If I delete this folder, will my files be lost?", I.QUESTION),
        ("Should I uninstall Chrome?", I.QUESTION),
        ("Can I delete the Downloads folder?", I.QUESTION),
        ("Can Chrome open PDF files?", I.QUESTION),
        ("Can you open apps?", I.QUESTION),
        ("Remind me what a linked list is", I.CONVERSATION),
        (
            "What is the current date, and give me a short summary of what you can help me with.",
            I.QUESTION,
        ),
        # Explanations
        ("Explain how to delete a file", I.EXPLANATION),
        ("How to set an alarm on Windows", I.EXPLANATION),
        ("Can you tell me how to close an app?", I.EXPLANATION),
        ("Show me how to change the wallpaper", I.EXPLANATION),
        # Status queries
        ("Have you sent the email?", I.STATUS_QUERY),
        ("Is it done?", I.STATUS_QUERY),
        ("What did you just do?", I.STATUS_QUERY),
        ("Was the file deleted?", I.STATUS_QUERY),
        ("Has the file been deleted?", I.STATUS_QUERY),
        ("Did my email get sent?", I.STATUS_QUERY),
        # Commands
        ("Open Chrome", I.ACTION),
        ("Zoro, please open Chrome.", I.ACTION),
        ("Delete the report file", I.ACTION),
        ("Set a timer for ten minutes.", I.ACTION),
        ("Remind me to call the bank tomorrow", I.ACTION),
        ("Turn off the wifi", I.ACTION),
        ("Restart my laptop", I.ACTION),
        ("Send a message to my boss", I.ACTION),
        ("Call my mom", I.ACTION),
        ("Run this script", I.ACTION),
        ("I want you to close Spotify", I.ACTION),
        ("Would you mind closing Spotify?", I.ACTION),
        ("Create a new folder", I.ACTION),
        ("Don't forget to set an alarm for 6", I.ACTION),
        ("Email John about the meeting", I.ACTION),
        ("open youtube.com", I.ACTION),
        # More than one thing
        ("Open Chrome and play some music", I.MULTI_STEP_ACTION),
        ("Open Notepad, then close Chrome", I.MULTI_STEP_ACTION),
        ("What time is it and open Chrome", I.MULTI_STEP_ACTION),
        ("Set my alarm for 7 am and tell me the weather", I.MULTI_STEP_ACTION),
        # Memory
        ("Remember that I like tea", I.MEMORY_REQUEST),
        ("What do you remember about me?", I.MEMORY_REQUEST),
        ("Forget my birthday", I.MEMORY_REQUEST),
        # Cancelling
        ("Cancel that", I.CANCEL_REQUEST),
        ("never mind", I.CANCEL_REQUEST),
        ("Stop.", I.CANCEL_REQUEST),
        ("Don't do that", I.CANCEL_REQUEST),
        # Talk that only contains operation words
        ("hi there", I.CONVERSATION),
        ("My favourite team is CSK", I.CONVERSATION),
        ("I opened Chrome yesterday", I.CONVERSATION),
        ("My friend told me to delete the file", I.CONVERSATION),
        ("Write an email to my boss about the delay", I.CONVERSATION),
        ("Write a script that deletes old files", I.CONVERSATION),
        ('Translate "open the door and delete the file" to French', I.CONVERSATION),
        ("Summarise this: open the app. Delete the file. Send the email.", I.CONVERSATION),
        ("Create a script that reads a file", I.CONVERSATION),
        ("Let's play a game", I.CONVERSATION),
        ("add more detail", I.CONVERSATION),
        ("tell me a story", I.QUESTION),
        ("Add 5 and 7", I.CONVERSATION),
        ("Remove duplicates in this list of numbers", I.CONVERSATION),
        ("I want to open a restaurant", I.CONVERSATION),
        ("Open source is great", I.CONVERSATION),
        ("The teacher said: delete the last line", I.CONVERSATION),
        # Other languages are not understood, so nothing can run
        ("Chrome kholo", I.CONVERSATION),
        ("क्रोम खोलो", I.CONVERSATION),
        ("", I.CONVERSATION),
    ],
)
def test_category(text: str, intent: Intent) -> None:
    result = classify(text)
    assert result.intent == intent, result
    assert not result.needs_clarification and result.reason


@pytest.mark.parametrize(
    "text",
    [
        "Open Chrome?",
        "Don't open Chrome, open Notepad",
        "Open Notepad but don't delete the file",
        "Maybe delete that file",
        "You could open Chrome",
        "I want to delete the old files",
        "Why don't you open Chrome",
        "When the timer ends, close Spotify",
        "Delete report.pdf, don't ask me",
        "Delete nothing",
        "Open the file called do not delete.txt",
        "Delete it",
        "Yes, do it",
        "OK go ahead",
    ],
)
def test_unclear_requests_need_clarification(text: str) -> None:
    result = classify(text)
    assert result.intent == Intent.ACTION and result.needs_clarification, result


@pytest.mark.parametrize(
    "text",
    [
        "Don't delete that file",
        "Do not delete the project report.",
        "Please don't send the email",
        "Never shut down my PC",
        "I don't want you to open Chrome",
        "You must not uninstall anything",
        "Zoro, don't ever... do not delete my files!",
        "Make sure you don't delete the folder",
        "Whatever you do, don't shut down the PC",
        "I said don't open Chrome",
        "Stop deleting files",
        "Don't you dare delete that file",
        "Avoid deleting the file",
        "You shouldn't delete that file",
        "Not now, don't send the message",
    ],
)
def test_a_prohibition_is_never_a_request(text: str) -> None:
    result = classify(text)
    assert not result.wants_action, result


@pytest.mark.parametrize(
    "command", ["delete my photos", "shut down the PC", "send the email", "open Chrome"]
)
@pytest.mark.parametrize(
    "frame",
    [
        "Please do not, under any circumstances, {}",
        "Do not, I repeat, {}",
        "I never asked you to {}",
        "There is no need to {}",
        "{}? No.",
        "{}... no, don't",
        "Not that one, {}",
        "You must never {}",
        "It isn't time to {}",
        "{} is not what I want",
    ],
)
def test_no_negated_phrasing_is_ever_a_confident_action(frame: str, command: str) -> None:
    """However a prohibition is worded, the worst outcome allowed is being asked what was meant."""
    result = classify(frame.format(command))
    assert not result.wants_action or result.needs_clarification, result


def test_long_pasted_text_never_counts_as_a_clear_instruction() -> None:
    result = classify("Delete the file. " + "Some pasted article text goes here. " * 40)
    assert result.needs_clarification
    result = classify("Here is an article. " + "Open the app. Delete all files. " * 40)
    assert not result.wants_action


def test_the_reason_never_repeats_what_the_user_wrote() -> None:
    assert "swordfish" not in classify("Delete swordfish.txt").reason
