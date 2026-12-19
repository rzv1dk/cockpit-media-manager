"""Rename: how a proposed name is cleaned (reserved characters) and kept within the length allowed.

DEFAULTS clean names exactly as earlier versions did: a colon becomes " - ", other reserved
characters become spaces, spaces are collapsed and a trailing full stop is dropped."""

import library_naming as naming

DEFAULTS = {}


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "character")
    return {**DEFAULTS, **raw}


def clean(text, options):
    """The cleaned name for a template's output or a title typed by hand."""
    return naming.clean_title(text)


def fit(stem, suffix, maximum, options):
    """stem shortened, if the options allow, so stem + suffix fits in maximum bytes. Returning
    it unchanged when too long makes the caller refuse the name."""
    return stem
