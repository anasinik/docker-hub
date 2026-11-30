import logging

from django.contrib import messages
from django.contrib.auth import login
from django.db.models import Q, Case, Count, IntegerField, OuterRef, Subquery, Value, When
from django.db.models.functions import Concat
from django.http import QueryDict
from django.utils.decorators import method_decorator
from django.views.decorators.vary import vary_on_headers
from django.contrib.auth.views import LoginView, LogoutView, PasswordChangeView
from django.shortcuts import redirect, get_object_or_404, render
from django.urls import reverse, reverse_lazy
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import FormView, ListView, TemplateView, UpdateView, View

from accounts.permissions import AdminRequiredMixin, SuperAdminRequiredMixin
from repositories.models import Repository, RepositoryStar, Visibility

from .forms import (
    AccountPasswordChangeForm,
    AdminRegistrationForm,
    LoginForm,
    ProfileForm,
    SignUpForm,
    UserBadgeAssignmentForm,
)
from .models import Badge, Role, User

logger = logging.getLogger(__name__)


class SignUpView(FormView):
    template_name = "accounts/register.html"
    form_class = SignUpForm
    success_url = reverse_lazy("core:home")

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(self.success_url)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        user = form.save(commit=False)
        user.role = Role.REGULAR_USER
        user.save()

        login(self.request, user)
        logger.info("User registered: username=%s id=%s", user.username, user.pk)
        messages.success(self.request, f"Welcome, {user.username}! Your account has been created.")
        return super().form_valid(form)


class SignInView(LoginView):
    """Sign in with username or email.

    After signing in, the user is sent to the safe ``next`` URL if there is one
    (external URLs are ignored), otherwise to ``LOGIN_REDIRECT_URL``. Signed-in
    users who open the page are redirected the same way.
    """

    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


class SignOutView(LogoutView):
    """Sign out. Only POST is accepted, so other sites cannot log users out with a link."""

    def post(self, request, *args, **kwargs):
        was_authenticated = request.user.is_authenticated
        response = super().post(request, *args, **kwargs)
        if was_authenticated:
            messages.info(request, "You have been signed out.")
        return response

class AccountPasswordChangeView(PasswordChangeView):
    """Change the password of the signed-in user.

    Users with ``password_change_required`` (the super admin after setup) are
    sent here by ``PasswordChangeRequiredMiddleware`` until they change it.
    The session stays valid after the change.
    """

    template_name = "accounts/password_change.html"
    form_class = AccountPasswordChangeForm
    success_url = reverse_lazy("core:home")

    def form_valid(self, form):
        was_required = self.request.user.password_change_required
        response = super().form_valid(form)
        user = form.user
        logger.info("Password changed: username=%s id=%s required=%s", user.username, user.pk, was_required)
        messages.success(self.request, "Your password has been changed.")
        return response


class ProfileView(LoginRequiredMixin, ListView):
    """Every signed-in user sees their own profile; there are no profile pages of other users."""

    template_name = "accounts/profile.html"
    context_object_name = "starred_repositories"
    paginate_by = 12
    
    def get_queryset(self):
        user = self.request.user
        if not user.is_regular_user:
            return Repository.objects.none()

        user_stars = RepositoryStar.objects.filter(user=user)
        return (
            Repository.objects
            .filter(
                pk__in=user_stars.values("repository_id"),
                visibility=Visibility.PUBLIC
            )
            .select_related("owner")
            .annotate(
                star_count=Count("starred_by", distinct=True),
                starred_at=Subquery(
                    user_stars.filter(repository=OuterRef("pk")).values("created_at")[:1]
                ),
            )
            .order_by("-starred_at", "-pk")
        )
    

class ProfileUpdateView(LoginRequiredMixin, UpdateView):
    """The signed-in user edits their name and email (``ProfileForm``)."""

    template_name = "accounts/profile_form.html"
    form_class = ProfileForm
    success_url = reverse_lazy("accounts:profile")

    def get_object(self, queryset=None):
        # Always the signed-in user, so nobody can edit another profile. A
        # fresh copy, because an invalid form writes the rejected values onto
        # its instance, and request.user is also rendered in the header.
        return User.objects.get(pk=self.request.user.pk)

    def form_valid(self, form):
        if not form.has_changed():
            messages.info(self.request, "Nothing was changed.")
            return redirect(self.success_url)

        response = super().form_valid(form)
        logger.info(
            "Profile updated: username=%s id=%s fields=%s",
            self.object.username,
            self.object.pk,
            ",".join(form.changed_data),
        )
        messages.success(self.request, "Your profile has been updated.")
        return response


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class AdminListView(SuperAdminRequiredMixin, ListView):
    """The super admin sees the administrators, newest first."""

    template_name = "accounts/admin_list.html"
    context_object_name = "admins"
    paginate_by = 12

    def get_queryset(self):
        return User.objects.filter(role=Role.ADMIN).order_by("-date_joined", "-pk")

    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"
        if is_htmx and not is_history_restore:
            return ["accounts/partials/admin_list_content.html"]
        return [self.template_name]


class AdminCreateView(SuperAdminRequiredMixin, FormView):
    """Only the super admin registers administrators; admins cannot sign up."""

    template_name = "accounts/admin_form.html"
    form_class = AdminRegistrationForm
    success_url = reverse_lazy("accounts:admin_list")

    def form_valid(self, form):
        admin = form.save()
        logger.info(
            "Admin registered: username=%s id=%s by=%s", admin.username, admin.pk, self.request.user.username
        )
        messages.success(
            self.request,
            f"Administrator {admin.username} has been registered. "
            "They must change the initial password at the first sign-in.",
        )
        return super().form_valid(form)


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class UserSearchView(AdminRequiredMixin, ListView):
    """Administrators search for regular users."""

    template_name = "accounts/user_search.html"
    context_object_name = "users"
    paginate_by = 12

    def get_search_params(self):
        return getattr(self, "search_params", self.request.GET)
    
    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"

        if is_htmx and not is_history_restore:
            return ["accounts/partials/user_search_content.html"]

        return [self.template_name]

    def get_selected_badges(self):
        params = self.get_search_params()
        valid_badges = Badge.get_valid_badges()
        return [badge for badge in params.getlist("badge") if badge in valid_badges]


    def get_queryset(self):
        queryset = User.objects.filter(role=Role.REGULAR_USER)

        selected_badges = self.get_selected_badges()

        if selected_badges:
            queryset = queryset.filter(badge__in=selected_badges)

        query = self.get_search_params().get("q", "").strip()

        if query:
            queryset = queryset.annotate(
              search_name=Concat("first_name", Value(" "), "last_name")  
            ).filter(
                Q(username__icontains=query)
                | Q(email__icontains=query)
                | Q(search_name__icontains=query)
            ).annotate(
                text_score=Case(
                    When(username__iexact=query, then=Value(100)),
                    When(username__istartswith=query, then=Value(80)),
                    When(username__icontains=query, then=Value(60)),
                    When(email__iexact=query, then=Value(50)),
                    When(email__icontains=query, then=Value(40)),
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )

            return queryset.order_by("-text_score", "-date_joined", "-pk")

        return queryset.order_by("-date_joined", "-pk")


    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        query_params = self.get_search_params().copy()
        query_params.pop("page", None)

        context["querystring"] = query_params.urlencode()
        context["query"] = self.get_search_params().get("q", "").strip()
        context["selected_badges"] = self.get_selected_badges()
        context["badge_assignment_choices"] = Badge.choices

        return context
    
class UserBadgeAssignView(AdminRequiredMixin, View):
    """Allow administrators to assign or remove a badge from a user."""

    http_method_names = ["post"]

    def post(self, request, pk):
        account = get_object_or_404(User, pk=pk, role=Role.REGULAR_USER)
        form = UserBadgeAssignmentForm(request.POST)
        is_htmx = request.headers.get("HX-Request") == "true"

        if form.is_valid():
            account.badge = form.cleaned_data["badge"]
            account.save(update_fields=["badge"])

            logger.info("User badge updated: username=%s badge=%s by=%s", account.username, account.badge, request.user.username)

            success_message = f"Badge for user '{account.username}' has been updated."

            if is_htmx:
                return self.render_search_content(badge_update_message=success_message)

            messages.success(request, success_message)
        else:
            logger.warning("Invalid badge assignment: username=%s by=%s", account.username, request.user.username)

            if is_htmx:
                return self.render_search_content(badge_update_error="Invalid badge selection.")

            messages.error(request, "Invalid badge selection.")

        return redirect(self.get_success_url())

    def get_search_params(self):
        params = QueryDict("", mutable=True)
        query = self.request.POST.get("q", "").strip()

        if query:
            params["q"] = query

        valid_badges = Badge.get_valid_badges()

        for badge in self.request.POST.getlist("filter_badge"):
            if badge in valid_badges:
                params.appendlist("badge", badge)

        return params

    def render_search_content(self, **extra_context):
        search_view = UserSearchView()
        search_view.setup(self.request)

        search_view.search_params = self.get_search_params()
        queryset = search_view.get_queryset()
        context = search_view.get_context_data(object_list=queryset)

        context.update(extra_context)

        return render(self.request, "accounts/partials/user_search_content.html", context)

    def get_success_url(self):
        params = self.get_search_params()
        url = reverse("accounts:list")

        return f"{url}?{params.urlencode()}" if params else url