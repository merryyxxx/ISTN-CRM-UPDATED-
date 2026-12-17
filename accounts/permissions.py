"""Role -> permission map. '*' means everything."""
ROLE_PERMS = {
    "OWNER": {"*"},
    "COUNSELLOR": {
        "leads.view", "leads.edit",
        "students.view", "students.edit",
        "enroll", "fees.view", "voice", "messages", "templates.edit",
    },
    "ACCOUNTANT": {
        "students.view",
        "fees.view", "fees.edit",
        "finance.view", "finance.edit",
        "reminders", "voice", "messages", "templates.edit",
    },
}


def has_perm(user, perm):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    perms = ROLE_PERMS.get(user.role, set())
    return "*" in perms or perm in perms
