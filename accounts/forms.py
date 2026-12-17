from django import forms


class OTPForm(forms.Form):
    code = forms.CharField(
        label="6-digit code", max_length=6, min_length=6,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code",
                                      "autofocus": True, "pattern": "[0-9]{6}"}),
    )
