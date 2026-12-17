from django.conf import settings


def institute(request):
    return {
        "ADMIN_PATH": settings.ADMIN_URL,
        "INSTITUTE_NAME": settings.INSTITUTE_NAME,
        "INSTITUTE_SHORT": settings.INSTITUTE_SHORT,
        "INSTITUTE_ADDRESS": settings.INSTITUTE_ADDRESS,
        "INSTITUTE_PAN": settings.INSTITUTE_PAN,
        "INSTITUTE_PHONE": settings.INSTITUTE_PHONE,
        "INSTITUTE_EMAIL": settings.INSTITUTE_EMAIL,
        "INSTITUTE_WEBSITE": settings.INSTITUTE_WEBSITE,
    }
