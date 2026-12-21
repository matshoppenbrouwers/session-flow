"""A small public contract for the audit exercise."""


def can_view(member, permitted):
    return member is not None and member in permitted


def deliver(key, send, log):
    send(key)
    log(("logged", key))
