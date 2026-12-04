class QuerySyntaxError(ValueError):
    
    def __init__(self, message, position=None):
        # position is the 0-based index in the query text (None when it is not about one place);
        # __str__ shows it 1-based ("at character N") for people reading the message
        super().__init__(message)
        self.message = message
        self.position = position

    def __str__(self):
        if self.position is None:
            return self.message
        return f"{self.message} (at character {self.position + 1})"
