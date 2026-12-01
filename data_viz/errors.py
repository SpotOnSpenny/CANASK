###########################################################################################
#                                 Errors meant to be read                                 #
###########################################################################################


class UserFacingError(ValueError):
    """A refusal whose message was written for the person who asked: "That isn't a chart you can
    start this page on." A route may show `str(error)` as it stands.

    It is a ValueError so code that already catches ValueError keeps working, but a route must
    show ONLY this type. Any other ValueError (a failed int(), a bad value three calls down) is
    a bug: its text was written for a developer, and showing it would both confuse the user and
    hide the bug from the log. Same idea as das_filter_expr.FilterSyntaxError and
    confluence.UnalignableVisualError, for the helpers that have no narrower type of their own."""
