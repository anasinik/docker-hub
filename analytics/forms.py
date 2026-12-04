from django import forms

from analytics.logquery import QuerySyntaxError, parse, to_elasticsearch
from analytics.logquery.fields import FIELDS, IntegerField
from analytics.logquery.parser import MAX_QUERY_LENGTH
from analytics.search import LEVELS, LogSearchCriteria

DATETIME_LOCAL_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"]


class DateTimeLocalInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, attrs=None):
        super().__init__(attrs={"step": 1, **(attrs or {})}, format="%Y-%m-%dT%H:%M:%S")


class LogSearchForm(forms.Form):

    after = forms.DateTimeField(
        label="From",
        required=False,
        input_formats=DATETIME_LOCAL_FORMATS,
        widget=DateTimeLocalInput(),
    )
    before = forms.DateTimeField(
        label="To",
        required=False,
        input_formats=DATETIME_LOCAL_FORMATS,
        widget=DateTimeLocalInput(),
    )
    levels = forms.MultipleChoiceField(
        label="Level",
        required=False,
        choices=[(level, level.title()) for level in LEVELS],
        widget=forms.CheckboxSelectMultiple,
    )
    text = forms.CharField(
        label="Message contains",
        required=False,
        max_length=200,
        widget=forms.TextInput(attrs={"type": "search", "placeholder": "e.g. repository deleted", "autocomplete": "off"}),
    )

    def clean(self):
        cleaned_data = super().clean()
        after, before = cleaned_data.get("after"), cleaned_data.get("before")
        if after and before and after > before:
            raise forms.ValidationError("“From” must not be later than “To”.")
        return cleaned_data

    def to_criteria(self):
        data = self.cleaned_data
        return LogSearchCriteria(
            after=data["after"],
            before=data["before"],
            levels=tuple(data["levels"]),
            text=data["text"],
        )


class LogQueryForm(forms.Form):
    """A query in the log query language (docs/log-query-syntax.md), built in the query builder or typed."""

    q = forms.CharField(
        label="Query",
        max_length=MAX_QUERY_LENGTH,
        error_messages={"required": "Build a query above or type one."},
        widget=forms.Textarea(attrs={
            "rows": 3,
            "spellcheck": "false",
            "autocomplete": "off",
            "placeholder": '(level:WARNING OR level:ERROR) AND message:"error occured"',
        }),
    )

    def clean_q(self):
        text = self.cleaned_data["q"]
        try:
            self.tree = parse(text)
            self.elasticsearch_query = to_elasticsearch(self.tree)
        except QuerySyntaxError as error:
            raise forms.ValidationError(str(error), code="invalid_query") from None
        return text


# How the query builder shows the fields of the query language. The fields and their
# operators come from analytics.logquery.fields.FIELDS, so the builder and the parser agree.
BUILDER_FIELDS = {
    "level": {"label": "Level", "input": "select", "choices": list(LEVELS)},
    "message": {"label": "Message", "input": "text", "placeholder": "word or phrase"},
    "logger": {"label": "Logger", "input": "text", "placeholder": "e.g. repositories"},
    "username": {"label": "Username", "input": "text"},
    "http_status": {"label": "HTTP status", "input": "number"},
    "timestamp": {"label": "Time", "input": "datetime"},
}

OPERATOR_LABELS = {":": "is", ">": "greater than", ">=": "at least", "<": "less than", "<=": "at most"}
FIELD_OPERATOR_LABELS = {
    ("message", ":"): "contains",
    ("timestamp", ">"): "after",
    ("timestamp", ">="): "from",
    ("timestamp", "<"): "before",
    ("timestamp", "<="): "until",
}


def builder_fields():
    """Fields, operators and value inputs for the query builder (sent to the browser as JSON)."""
    result = []
    for name, field in FIELDS.items():
        spec = {
            "name": name,
            **BUILDER_FIELDS[name],
            "operators": [
                {"value": operator, "label": FIELD_OPERATOR_LABELS.get((name, operator), OPERATOR_LABELS[operator])}
                for operator in field.operators
            ],
        }
        if isinstance(field, IntegerField):
            spec.update(min=field.minimum, max=field.maximum)
        result.append(spec)
    return result
