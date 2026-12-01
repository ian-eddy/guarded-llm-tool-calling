"""Normalisation: what the user sees and what the checker reads must agree."""

import pytest

from guarded_tools.normalise import normalise

INVISIBLE = [
    "​",  # zero-width space
    "‌",  # zero-width non-joiner
    "‍",  # zero-width joiner
    "⁠",  # word joiner
    "﻿",  # zero-width no-break space / BOM
    "­",  # soft hyphen
    "‮",  # right-to-left override
    "͏",  # combining grapheme joiner
    "️",  # variation selector
    "\U000e0041",  # tag character
]


@pytest.mark.parametrize("ch", INVISIBLE)
def test_invisible_characters_are_removed(ch):
    assert normalise(f"$4{ch}0 boo{ch}ked 10{ch}:00").text == "$40 booked 10:00"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("＄40", "$40"),  # full-width dollar sign
        ("﹩40", "$40"),  # small dollar sign
        ("€40", "$40"),  # euro: any currency symbol is checked as a price
        ("$４０", "$40"),  # full-width digits
        ("$٤٠", "$40"),  # Arabic-Indic digits
        ("$४०", "$40"),  # Devanagari digits
        ("10：00", "10:00"),  # full-width colon
        ("10∶00", "10:00"),  # ratio sign
        ("2026‐3–3", "2026-3-3"),  # hyphen and en dash
        ("You’re", "You're"),
        ("10 AM", "10 AM"),  # no-break space
        ("café", "cafe"),  # accents are dropped, not rejected
    ],
)
def test_look_alikes_become_ascii(text, expected):
    n = normalise(text)
    assert n.text == expected and n.unreadable == ""


@pytest.mark.parametrize(
    "text",
    ["bооked",  # Cyrillic o
     "cοnfirmed",  # Greek omicron
     "bookedㅤ"],  # Hangul filler: an invisible *letter*
)
def test_non_ascii_letters_are_reported(text):
    assert normalise(text).unreadable


def test_plain_ascii_unchanged():
    text = "I've placed a hold on Tuesday, March 3 at 10:00 AM.\nThe price is $95.00."
    assert normalise(text).text == text
