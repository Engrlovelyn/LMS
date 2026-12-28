from django import forms

from .models import FeedbackReport


MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024


class FeedbackReportForm(forms.ModelForm):
    category = forms.ChoiceField(
        choices=FeedbackReport.Category.choices,
        required=True,
    )
    description = forms.CharField(
        max_length=5000,
        widget=forms.Textarea(
            attrs={
                "rows": 5,
                "placeholder": "Describe the error or improvement you would like to suggest.",
            }
        ),
    )

    class Meta:
        model = FeedbackReport
        fields = ["category", "description", "screenshot", "page_url"]
        widgets = {
            "screenshot": forms.ClearableFileInput(
                attrs={"accept": "image/*"}
            ),
            "page_url": forms.HiddenInput(),
        }

    def clean_screenshot(self):
        screenshot = self.cleaned_data.get("screenshot")
        if screenshot and screenshot.size > MAX_SCREENSHOT_BYTES:
            raise forms.ValidationError("The image must be 5 MB or smaller.")
        return screenshot


class FeedbackStatusForm(forms.Form):
    status = forms.ChoiceField(choices=FeedbackReport.Status.choices)
