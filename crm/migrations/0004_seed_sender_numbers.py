from django.db import migrations

# ISTN's WhatsApp numbers (editable later under WhatsApp > Numbers).
NUMBERS = [("WhatsApp 1", "9714382328"), ("WhatsApp 2", "9807960480"), ("WhatsApp 3", "9747726214")]


def seed(apps, schema_editor):
    SenderNumber = apps.get_model("crm", "SenderNumber")
    for i, (label, local) in enumerate(NUMBERS):
        SenderNumber.objects.get_or_create(phone="977" + local, defaults={"label": label, "position": i})


class Migration(migrations.Migration):
    dependencies = [("crm", "0003_sender_numbers")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
