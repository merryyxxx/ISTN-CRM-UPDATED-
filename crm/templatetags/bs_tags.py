"""Bikram Sambat dates. {{ some_date|bs }} -> '2 Poush 2083'"""
import nepali_datetime
from django import template

register = template.Library()
MONTHS = "Baisakh Jestha Ashadh Shrawan Bhadra Ashwin Kartik Mangsir Poush Magh Falgun Chaitra".split()


@register.filter
def bs(value):
    if not value:
        return ""
    try:
        d = nepali_datetime.date.from_datetime_date(value)
    except (ValueError, OverflowError):
        return ""
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"
