"""Minutes between the end of one visit and the start of the next."""


def transfer_minutes(durations, name, fixed_start=None):
    # Without a measurement, a placeholder must not disqualify a tight booking
    # before the prioritized route lookup has had a chance to check it.
    return durations.get(name, 20 if fixed_start is None else 0)


def arrival_deadline(start, lead):
    return start - lead if start is not None else None
