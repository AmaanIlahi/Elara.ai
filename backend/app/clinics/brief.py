"""The clinic brief: what the model is told about a clinic when a line opens.

Built from the public config only. It never opens a database, so it cannot hold
patient data. Keep it short: the model reads all of it on every turn.
"""

from datetime import date

DAY_NAMES = {
    "mon": "Monday",
    "tue": "Tuesday",
    "wed": "Wednesday",
    "thu": "Thursday",
    "fri": "Friday",
    "sat": "Saturday",
    "sun": "Sunday",
}


def _spoken_date(value: str) -> str:
    day = date.fromisoformat(value)
    return f"{day.strftime('%b')} {day.day} {day.year}"


def build_brief(config) -> str:
    lines = [
        f"{config.name}: {config.summary}",
        f"Address: {config.address}",
        f"Phone: {config.phone}",
    ]

    hours = [
        f"{day[:3].title()} {config.hours[day][0]}-{config.hours[day][1]}"
        for day in DAY_NAMES
        if day in config.hours
    ]
    closed = [DAY_NAMES[day] for day in DAY_NAMES if day not in config.hours]
    lines.append("Hours: " + "; ".join(hours))
    if closed:
        lines.append("Closed: " + ", ".join(closed))
    if config.closed_dates:
        lines.append("Closed dates: " + ", ".join(_spoken_date(d) for d in sorted(config.closed_dates)))

    age = config.booking.patient_age
    lines.append(f"Patient ages: {age.min} to {age.max}")

    lines.append("Doctors:")
    for doctor in config.doctors:
        days = "/".join(day.title() for day in DAY_NAMES if day in doctor.days)
        new = "" if doctor.accepts_new_patients else "; not taking new bookings by phone"
        lines.append(f"- {doctor.name}, {doctor.specialty}; treats {', '.join(doctor.treats)}; {days}{new}")

    if config.faq:
        lines.append("FAQ:")
        lines.extend(f"- {item.q}: {item.a}" for item in config.faq)
    lines.append(f"Handoff: {config.handoff}")
    return "\n".join(lines)
