"""Language-neutral tokenization and optional digit normalization."""

import re
import unicodedata

DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def normalize_digits(text):
    return text.translate(DIGITS)


def strip_diacritics(text):
    return "".join(char for char in unicodedata.normalize("NFD", text)
                   if unicodedata.category(char) != "Mn")


def words(text):
    return re.findall(r"[^\W_]+", normalize_digits(strip_diacritics(text.casefold())))
