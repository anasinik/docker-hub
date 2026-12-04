"""Fields that a log query can search, and how each condition becomes an Elasticsearch query.

Every field checks its operator and value (semantics) and builds the query clause:

    level:error             -> {"term": {"level": "ERROR"}}
    message:timeout         -> {"match": {"message": {"query": "timeout", "operator": "and"}}}
    message:"timed out"     -> {"match_phrase": {"message": "timed out"}}
    http_status>=500        -> {"range": {"http_status": {"gte": 500}}}

Only message is scored (relevance); the translator gives the other fields a constant score.
"""

from datetime import datetime, timedelta

from django.utils import timezone

from analytics.search import LEVELS

EQUALS = ":"
# query operator -> Elasticsearch range operator
COMPARISONS = {">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}


class Field:
    """A field that only supports ":" with an exact value (Elasticsearch keyword field)."""

    operators = (EQUALS,)
    scored = False  # True when the field decides the relevance of a hit

    def __init__(self, name):
        self.name = name

    def to_query(self, operator, value, quoted):
        # value errors are raised as ValueError with a message for the user
        return {"term": {self.name: self.clean(value)}}

    def clean(self, value):
        if not value:
            raise ValueError(f'"{self.name}" needs a value')
        return value


class LevelField(Field):

    def clean(self, value):
        level = value.upper()
        if level not in LEVELS:
            raise ValueError(f'"{value}" is not a log level, use one of: {", ".join(LEVELS)}')
        return level


class UsernameField(Field):
    # usernames are stored in lowercase (see accounts.identifiers)

    def clean(self, value):
        return super().clean(value).lower()


class LoggerField(Field):
    # Python loggers form a hierarchy: logger:repositories also finds "repositories.views"

    def to_query(self, operator, value, quoted):
        name = self.clean(value)
        return {
            "bool": {
                "should": [
                    {"term": {self.name: name}},
                    {"prefix": {self.name: f"{name}."}},
                ],
                "minimum_should_match": 1,
            }
        }


class MessageField(Field):
    # full-text field: a word may occur anywhere, "quoted words" must occur together as a phrase;
    # both are scored, so the results can be sorted by relevance

    scored = True

    def to_query(self, operator, value, quoted):
        text = self.clean(value.strip())
        if quoted:
            return {"match_phrase": {self.name: text}}
        # "connection-timeout" is analyzed into two words: both must occur (like the simple search)
        return {"match": {self.name: {"query": text, "operator": "and"}}}


class IntegerField(Field):

    operators = (EQUALS, *COMPARISONS)

    def __init__(self, name, minimum, maximum):
        super().__init__(name)
        self.minimum = minimum
        self.maximum = maximum

    def to_query(self, operator, value, quoted):
        number = self.clean(value)
        if operator == EQUALS:
            return {"term": {self.name: number}}
        return {"range": {self.name: {COMPARISONS[operator]: number}}}

    def clean(self, value):
        try:
            number = int(value)
        except ValueError:
            raise ValueError(f'"{self.name}" needs a whole number, not "{value}"') from None
        # a number outside the Elasticsearch field type would make the whole search fail
        if not self.minimum <= number <= self.maximum:
            raise ValueError(f'"{self.name}" must be between {self.minimum} and {self.maximum}')
        return number


class TimestampField(Field):
    # a date and time in the current time zone (like the simple log search);
    # a date alone means the whole day: timestamp<=2027-01-10 includes all of January 10

    operators = tuple(COMPARISONS)

    DATE_FORMAT = "%Y-%m-%d"
    DATETIME_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S")

    def to_query(self, operator, value, quoted):
        moment, whole_day = self.clean(value)

        if whole_day and operator in ("<=", ">"):
            # "up to and including the day" = "before the next day starts", and
            # "after the day" = "from the next day on"
            try:
                moment += timedelta(days=1)
            except OverflowError:  # there is no day after 9999-12-31
                raise ValueError(f'"{value}" is too far in the future') from None
            operator = "<" if operator == "<=" else ">="

        moment = timezone.make_aware(moment, timezone.get_current_timezone())
        return {"range": {self.name: {COMPARISONS[operator]: moment.isoformat()}}}

    def clean(self, value):
        value = value.strip()
        try:
            return datetime.strptime(value, self.DATE_FORMAT), True
        except ValueError:
            pass
        for date_format in self.DATETIME_FORMATS:
            try:
                return datetime.strptime(value, date_format), False
            except ValueError:
                pass
        raise ValueError(
            f'"{value}" is not a date, use YYYY-MM-DD or "YYYY-MM-DD HH:MM" (in quotes because of the ":")'
        )


FIELDS = {
    field.name: field
    for field in (
        LevelField("level"),
        MessageField("message"),
        LoggerField("logger"),
        UsernameField("username"),
        IntegerField("http_status", minimum=100, maximum=599),
        TimestampField("timestamp"),
    )
}
