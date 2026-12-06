import json
import logging

from django.core.paginator import Page, Paginator
from django.http import Http404
from django.utils.decorators import method_decorator
from django.views.decorators.vary import vary_on_headers
from django.views.generic import TemplateView

from accounts.permissions import AdminRequiredMixin
from analytics.forms import LogQueryForm, LogSearchForm, builder_fields
from analytics.logquery import ranks_by_relevance
from analytics.logquery.nodes import to_dict
from analytics.search import MAX_RESULT_WINDOW, LogQueryRejected, LogSearchError, query_logs, search_logs

logger = logging.getLogger(__name__)


class LogResultsMixin:
    # runs a log search for the requested page and puts the hits and the pagination into the context

    paginate_by = 50
    unavailable_message = "Log search is unavailable right now. Please try again later."
    rejected_message = "Elasticsearch could not run this query. Try a shorter or simpler query."

    def get_page_number(self):
        try:
            number = int(self.request.GET.get("page", 1))
        except ValueError:
            raise Http404("Invalid page number.")
        if number < 1 or (number - 1) * self.paginate_by >= MAX_RESULT_WINDOW:
            raise Http404("Invalid page number.")
        return number

    def get_querystring(self):
        # the query string without the page, for the pagination links
        query_params = self.request.GET.copy()
        query_params.pop("page", None)
        return query_params.urlencode()

    def add_results(self, context, search, *args):
        # returns the LogSearchResult, or None when Elasticsearch failed (the error is in the context)
        page_number = self.get_page_number()
        try:
            result = search(*args, page=page_number, per_page=self.paginate_by)
        except LogQueryRejected as error:
            logger.warning("Log search rejected by Elasticsearch: %s", error)
            context["search_error"] = self.rejected_message
            return None
        except LogSearchError as error:
            logger.warning("Log search failed: %s", error)
            context["search_error"] = self.unavailable_message
            return None

        if not result.hits and page_number > 1:
            raise Http404("That page contains no results.")

        # the hits of this page are already fetched so the paginator only needs the total
        paginator = Paginator(range(result.total), self.paginate_by)
        context.update(
            result=result,
            entries=result.hits,
            paginator=paginator,
            page_obj=Page(result.hits, page_number, paginator),
            is_paginated=paginator.num_pages > 1,
        )
        return result


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class LogSearchView(AdminRequiredMixin, LogResultsMixin, TemplateView):

    template_name = "analytics/log_search.html"
    partial_template_name = "analytics/partials/log_search_content.html"

    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"
        if is_htmx and not is_history_restore:
            return [self.partial_template_name]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = LogSearchForm(self.request.GET)
        context.update(form=form, querystring=self.get_querystring())

        if not form.is_valid():
            return context

        criteria = form.to_criteria()
        context.update(criteria=criteria, ranked_by_relevance=bool(criteria.text))
        result = self.add_results(context, search_logs, criteria)
        if result is None:
            return context

        logger.info(
            "Log search: after=%s before=%s levels=%s text=%r page=%s results=%s by=%s",
            criteria.after.isoformat() if criteria.after else "-",
            criteria.before.isoformat() if criteria.before else "-",
            ",".join(criteria.levels) or "-",
            criteria.text,
            context["page_obj"].number,
            result.total,
            self.request.user.username,
        )
        return context


class LogQueryView(AdminRequiredMixin, LogResultsMixin, TemplateView):
    """Query builder: a query with AND, OR, NOT and parentheses (analytics.logquery)."""

    template_name = "analytics/log_query.html"
    examples = (
        '(level:WARNING OR level:ERROR) AND message:"error occured"',
        "http_status>=500 AND NOT logger:django",
        'username:ana AND timestamp>="2027-01-10 08:00"',
    )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # an empty page until the query is submitted, so it does not start with an error
        form = LogQueryForm(self.request.GET if "q" in self.request.GET else None)
        context.update(form=form, builder_fields=builder_fields(), examples=self.examples)

        if not (form.is_bound and form.is_valid()):
            return context

        context.update(
            # the builder in the browser is drawn again from this tree
            builder_tree=to_dict(form.tree),
            elasticsearch_query=json.dumps(form.elasticsearch_query, indent=2),
            ranked_by_relevance=ranks_by_relevance(form.tree),
            querystring=self.get_querystring(),
        )
        result = self.add_results(context, query_logs, form.elasticsearch_query)
        if result is None:
            return context

        logger.info(
            "Log query: q=%r page=%s results=%s by=%s",
            form.cleaned_data["q"],
            context["page_obj"].number,
            result.total,
            self.request.user.username,
        )
        return context
