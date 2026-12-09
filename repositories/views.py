import base64
import binascii
import hmac
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.vary import vary_on_headers
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from accounts.permissions import AdminRequiredMixin, RegularUserRequiredMixin, has_role
from repositories.cache import public_version
from accounts.identifiers import normalize_login_identifier
from accounts.models import Role
from repositories.services.registry import auth as registry_auth
from repositories.services.registry.base import RegistryError
from repositories.services.registry.events import repositories_to_sync
from repositories.services.registry.factory import get_registry_client
from repositories.services.registry.sync import SyncNotConfiguredError, get_sync_client, sync_repository

from .forms import OfficialRepositoryForm, RepositoryDeleteForm, RepositoryForm, RepositorySettingsForm
from .models import Repository, RepositoryStar, Tag, Visibility

logger = logging.getLogger(__name__)


class RepositoryCreateView(RegularUserRequiredMixin, CreateView):
    """Regular users create their own repositories.

    Admins get 403: they manage official repositories instead (issue #28).
    """

    model = Repository
    form_class = RepositoryForm
    template_name = "repositories/repository_form.html"
    success_url = reverse_lazy("repositories:list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.request.user
        return kwargs

    def form_valid(self, form):
        response = super().form_valid(form)
        repository = self.object

        logger.info(
            "Repository created: path=%s id=%s visibility=%s",
            repository.registry_path,
            repository.pk,
            repository.visibility,
        )
        messages.success(self.request, f"Repository {repository.registry_path} has been created.")
        return response


class RepositorySettingsView(RegularUserRequiredMixin, UpdateView):
    """The owner changes a repository's description and visibility.

    Other users get 404, so a private repository does not reveal that it exists.
    """

    form_class = RepositorySettingsForm
    template_name = "repositories/repository_settings.html"
    context_object_name = "repository"
    # Overridden by the official repository views (issue #28), which reuse
    # this view and its templates under /repositories/official/.
    settings_url_name = "repositories:settings"
    delete_url_name = "repositories:delete"
    log_label = "Repository"

    def get_queryset(self):
        return Repository.objects.filter(owner=self.request.user).select_related("owner")

    def get_success_url(self):
        return reverse("repositories:detail", args=[self.object.pk])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["settings_url_name"] = self.settings_url_name
        context["delete_url_name"] = self.delete_url_name
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        repository = self.object

        logger.info(
            "%s settings updated: path=%s id=%s visibility=%s",
            self.log_label,
            repository.registry_path,
            repository.pk,
            repository.visibility,
            extra={"repo_id": repository.pk},
        )
        messages.success(self.request, f"Repository {repository.registry_path} has been updated.")
        return response


class RepositoryDeleteView(RegularUserRequiredMixin, DeleteView):
    """The owner deletes a repository after typing its name to confirm.

    Its images are deleted from the registry first; stars and tags are deleted
    with it (cascade). If the registry cannot be reached the repository is kept,
    so its images never stay behind for a new repository with the same name.
    Other users get 404, so a private repository does not reveal that it exists.
    """

    form_class = RepositoryDeleteForm
    template_name = "repositories/repository_confirm_delete.html"
    context_object_name = "repository"
    success_url = reverse_lazy("repositories:list")
    # Overridden by OfficialRepositoryDeleteView (issue #28).
    settings_url_name = "repositories:settings"
    delete_url_name = "repositories:delete"
    log_label = "Repository"

    def get_queryset(self):
        return Repository.objects.filter(owner=self.request.user).select_related("owner")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["repository"] = self.object
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["settings_url_name"] = self.settings_url_name
        context["delete_url_name"] = self.delete_url_name
        return context

    def form_valid(self, form):
        path = self.object.registry_path
        repository_id = self.object.pk

        try:
            deleted_manifests = get_registry_client().delete_repository(path)
        except RegistryError as error:
            logger.warning(
                "Registry unavailable, %s not deleted: path=%s id=%s error=%s",
                self.log_label.lower(),
                path,
                repository_id,
                error,
                extra={"repo_id": repository_id},
            )
            messages.error(
                self.request,
                "The container registry is not available, so the images could not be deleted. "
                "The repository was kept; please try again later.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=503)

        response = super().form_valid(form)

        logger.info(
            "%s deleted: path=%s id=%s manifests=%s",
            self.log_label,
            path,
            repository_id,
            deleted_manifests,
            extra={"repo_id": repository_id},
        )
        messages.success(self.request, f"Repository {path} has been deleted.")
        return response


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class UserRepositoryListView(RegularUserRequiredMixin, ListView):
    """The logged-in user's own repositories, public and private."""

    template_name = "repositories/repository_list.html"
    context_object_name = "repositories"
    paginate_by = 12
    
    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = (
            self.request.headers.get("HX-History-Restore-Request") == "true"
        )

        if is_htmx and not is_history_restore:
            return ["repositories/partials/repository_content.html"]

        return [self.template_name]

    def get_queryset(self):
        return (
            Repository.objects
            .filter(owner=self.request.user)
            .select_related("owner")
            .annotate(star_count=Count("starred_by"))
            .order_by("-updated_at", "-pk")
        )


class OfficialRepositoryCreateView(AdminRequiredMixin, CreateView):
    """Admins create official repositories, addressed only by ``name`` (issue #28)."""

    model = Repository
    form_class = OfficialRepositoryForm
    template_name = "repositories/repository_form.html"
    success_url = reverse_lazy("repositories:official_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["form_title"] = "Create official repository"
        context["form_url_name"] = "repositories:official_create"
        context["is_official_form"] = True
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        repository = self.object

        logger.info(
            "Official repository created: path=%s id=%s visibility=%s",
            repository.registry_path,
            repository.pk,
            repository.visibility,
            extra={"repo_id": repository.pk},
        )
        messages.success(self.request, f"Official repository {repository.registry_path} has been created.")
        return response


class OfficialRepositorySettingsView(AdminRequiredMixin, RepositorySettingsView):
    """Any admin changes the description and visibility of any official repository."""

    settings_url_name = "repositories:official_settings"
    delete_url_name = "repositories:official_delete"
    log_label = "Official repository"

    def get_queryset(self):
        return Repository.objects.filter(is_official=True).select_related("owner")


class OfficialRepositoryDeleteView(AdminRequiredMixin, RepositoryDeleteView):
    """Any admin deletes any official repository, with its images in the registry."""

    success_url = reverse_lazy("repositories:official_list")
    settings_url_name = "repositories:official_settings"
    delete_url_name = "repositories:official_delete"
    log_label = "Official repository"

    def get_queryset(self):
        return Repository.objects.filter(is_official=True).select_related("owner")


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class OfficialRepositoryListView(AdminRequiredMixin, ListView):
    """All official repositories, public and private, for admins."""

    template_name = "repositories/official_repository_list.html"
    context_object_name = "repositories"
    paginate_by = 12

    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"

        if is_htmx and not is_history_restore:
            return ["repositories/partials/official_repository_content.html"]

        return [self.template_name]

    def get_queryset(self):
        return (
            Repository.objects
            .filter(is_official=True)
            .select_related("owner")
            .annotate(star_count=Count("starred_by"))
            .order_by("-updated_at", "-pk")
        )


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class RepositoryListView(ListView):
    model = Repository
    template_name = "repositories/repository_search.html"
    context_object_name = "repositories"
    paginate_by = 12
    
    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"

        if is_htmx and not is_history_restore:
            return ["repositories/partials/search_content.html"]

        return [self.template_name]
    
    def get_queryset(self):
        queryset = (
            Repository.objects
            .filter(visibility=Visibility.PUBLIC)
            .select_related("owner")
            .annotate(star_count=Count("starred_by"))
        )

        official = self.request.GET.get("official")

        if official == "1":
            queryset = queryset.filter(is_official=True)
        elif official == "0":
            queryset = queryset.filter(is_official=False)

        selected_badges = self.request.GET.getlist("badge")

        if selected_badges:
            queryset = queryset.filter(owner__badge__in=selected_badges)

        query = self.request.GET.get("q", "").strip()

        if query:
            queryset = queryset.filter(
                Q(name__icontains=query)
                | Q(description__icontains=query)
                | Q(owner__username__icontains=query)
            ).annotate(
                text_score=Case(
                    When(name__iexact=query, then=Value(100)),
                    When(name__istartswith=query, then=Value(80)),
                    When(name__icontains=query, then=Value(60)),
                    When(owner__username__icontains=query, then=Value(40)),
                    When(description__icontains=query, then=Value(20)),
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )

            return queryset.order_by("-text_score", "-star_count", "-updated_at", "-pk")
        return queryset.order_by("-star_count", "-updated_at", "-pk")
                                
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        query_params = self.request.GET.copy()
        query_params.pop("page", None)

        context["querystring"] = query_params.urlencode()
        context["selected_badges"] = self.request.GET.getlist("badge")
        context["public_version"] = public_version()
        context["is_default_search"] = not (
            self.request.GET.get("q", "").strip()
            or self.request.GET.get("official")
            or self.request.GET.getlist("badge")
        )

        return context
    
class RepositoryDetailView(DetailView):
    model = Repository
    template_name = "repositories/repository_detail.html"
    context_object_name = "repository"

    def get_queryset(self):
        return visible_repositories(self.request.user).annotate(star_count=Count("starred_by"))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Tags are synced from the registry on push (RegistryEventsView), so
        # the page does not call the registry.
        # Only the newest tags; the full list is on the tags page (issue #27).
        context["tags"] = self.object.tags.all()[:DETAIL_TAG_LIMIT]
        context["tag_count"] = self.object.tags.count()

        user = self.request.user
        context["is_starred"] = (
            user.is_authenticated
            and self.object.starred_by.filter(pk=user.pk).exists()
        )
        context["can_star"] = (
            has_role(user, Role.REGULAR_USER)
            and self.object.is_public
            and self.object.owner_id != user.pk
        )

        return context
    
class RepositoryStarToggleView(RegularUserRequiredMixin, View):
    """A regular user stars or un-stars someone else's public repository.
    """
    http_method_names = ["post"]

    def post(self, request, pk):
        repository = get_object_or_404(Repository.objects.select_related("owner"), pk=pk, visibility=Visibility.PUBLIC)

        if repository.owner_id == request.user.pk:
            raise PermissionDenied("You cannot star your own repository.")

        star, created = RepositoryStar.objects.get_or_create(repository=repository, user=request.user)

        if not created:
            star.delete()

        logger.info(
            "Repository %s: path=%s id=%s user_id=%s",
            "starred" if created else "unstarred",
            repository.registry_path,
            repository.pk,
            request.user.pk,
            extra={"repo_id": repository.pk},
        )

        if request.headers.get("HX-Request") != "true":
            return redirect("repositories:detail", pk=repository.pk)

        repository.star_count = repository.star_records.count()
        return render(request, "repositories/partials/star_toggle_response.html", {"repository": repository, "is_starred": created})


DETAIL_TAG_LIMIT = 5

# Allowed values of the "sort" parameter on the tags page: (label, ordering).
# Every ordering ends with a unique key (tag names are unique per repository),
# so pages never repeat or skip tags.
TAG_SORT_OPTIONS = {
    "newest": ("Newest", ("-pushed_at", "name")),
    "oldest": ("Oldest", ("pushed_at", "name")),
    "name": ("Name (A-Z)", ("name",)),
    "-name": ("Name (Z-A)", ("-name",)),
    "size": ("Largest first", (F("size").desc(nulls_last=True), "name")),
}
DEFAULT_TAG_SORT = "newest"


def normalize_tag_sort(value):
    """Return ``value`` if it is an allowed sort, otherwise the default."""
    return value if value in TAG_SORT_OPTIONS else DEFAULT_TAG_SORT


def visible_repositories(user):
    """Repositories ``user`` may view on the repository and tags pages.

    Public ones, the user's own private ones and, for admins, also private
    official repositories (the same rules as ``registry_auth.granted_actions``).
    Others get 404, so a private repository does not reveal that it exists.
    Explore does not use this: it lists only public repositories.
    """
    queryset = Repository.objects.select_related("owner")
    if not user.is_authenticated:
        return queryset.filter(visibility=Visibility.PUBLIC)
    visible = Q(visibility=Visibility.PUBLIC) | Q(owner=user)
    if user.is_admin:
        visible |= Q(is_official=True)
    return queryset.filter(visible)


def can_manage_repository(user, repository):
    """Whether ``user`` may manage ``repository`` (e.g. delete its tags).

    Any admin manages an official repository; a user repository is managed
    only by its owner (admins have no rights there, as in ``granted_actions``).
    """
    if not user.is_authenticated:
        return False
    if repository.is_official:
        return user.is_admin
    return repository.owner_id == user.pk


@method_decorator(vary_on_headers("HX-Request", "HX-History-Restore-Request"), name="dispatch")
class RepositoryTagListView(ListView):
    """All tags of a repository, filtered by name (``q``) and sorted (``sort``).

    Tags come from the ``Tag`` table (synced on push), so the page does not
    call the registry.
    """

    template_name = "repositories/tag_list.html"
    context_object_name = "tags"
    paginate_by = 25

    def get_template_names(self):
        is_htmx = self.request.headers.get("HX-Request") == "true"
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"

        if is_htmx and not is_history_restore:
            return ["repositories/partials/tag_content.html"]

        return [self.template_name]

    def get_queryset(self):
        self.repository = get_object_or_404(visible_repositories(self.request.user), pk=self.kwargs["pk"])
        self.query = self.request.GET.get("q", "").strip()
        self.sort = normalize_tag_sort(self.request.GET.get("sort", ""))

        queryset = Tag.objects.filter(repository=self.repository)
        if self.query:
            queryset = queryset.filter(name__icontains=self.query)
        return queryset.order_by(*TAG_SORT_OPTIONS[self.sort][1])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        query_params = self.request.GET.copy()
        query_params.pop("page", None)

        context["repository"] = self.repository
        context["query"] = self.query
        context["sort"] = self.sort
        context["sort_options"] = [(value, label) for value, (label, _) in TAG_SORT_OPTIONS.items()]
        context["querystring"] = query_params.urlencode()
        context["total_tags"] = self.repository.tags.count()
        context["registry_host"] = settings.REGISTRY_PUBLIC_HOST
        context["can_delete_tags"] = can_manage_repository(self.request.user, self.repository)
        return context


class TagDeleteView(LoginRequiredMixin, View):
    """Delete a tag: the owner of a user repository, any admin for an official one.

    The registry (registry:2) deletes manifests by digest, not single tags, so
    every tag of the repository with the same digest is deleted too; the
    confirmation page lists them. Users who may not manage the repository get
    404, so a private repository does not reveal that it exists. If the
    registry cannot be reached, nothing is deleted (503).
    """

    template_name = "repositories/tag_confirm_delete.html"
    http_method_names = ["get", "post"]

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.repository = get_object_or_404(Repository.objects.select_related("owner"), pk=kwargs["pk"])
            if not can_manage_repository(request.user, self.repository):
                raise Http404("No repository found matching the query")
            self.tag = get_object_or_404(Tag, pk=kwargs["tag_pk"], repository=self.repository)
        # LoginRequiredMixin.dispatch redirects anonymous users to the login page.
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self):
        return {
            "repository": self.repository,
            "tag": self.tag,
            "same_digest_tags": list(self.tag.tags_with_same_digest()),
        }

    def get(self, request, pk, tag_pk):
        return render(request, self.template_name, self.get_context_data())

    def post(self, request, pk, tag_pk):
        repository = self.repository
        tag = self.tag
        path = repository.registry_path

        try:
            deleted_manifest = get_registry_client().delete_manifest(path, tag.digest)
        except RegistryError as error:
            logger.warning(
                "Registry unavailable, tag not deleted: path=%s tag=%s digest=%s error=%s",
                path,
                tag.name,
                tag.digest,
                error,
                extra={"repo_id": repository.pk},
            )
            messages.error(
                request,
                "The container registry is not available, so the tag could not be deleted. "
                "The tag was kept; please try again later.",
            )
            return render(request, self.template_name, self.get_context_data(), status=503)

        # False means the registry no longer has the manifest (404), so the
        # rows are stale and are deleted as well.
        deleted_tags = Tag.objects.filter(repository=repository, digest=tag.digest)
        names = sorted(deleted_tags.values_list("name", flat=True))
        deleted_tags.delete()

        logger.info(
            "Tag deleted: path=%s tags=%s digest=%s registry_deleted=%s",
            path,
            ",".join(names),
            tag.digest,
            deleted_manifest,
            extra={"repo_id": repository.pk},
        )
        others = [name for name in names if name != tag.name]
        message = f"Tag {path}:{tag.name} has been deleted."
        if others:
            message += f" Also deleted (same image): {', '.join(others)}."
        messages.success(request, message)
        return redirect("repositories:tags", pk=repository.pk)


def token_error(status, code, description):
    """OAuth2 style error body for the registry token endpoint."""
    response = JsonResponse({"error": code, "error_description": description}, status=status)
    if status == 401:
        response["WWW-Authenticate"] = 'Basic realm="registry"'
    return response


def basic_auth_credentials(request):
    """Return ``(username, password)`` from a Basic Authorization header.

    Returns None when there is no header (anonymous request) and raises
    ValueError when the header is malformed.
    """
    header = request.headers.get("Authorization", "")
    if not header:
        return None
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        raise ValueError("unsupported authorization scheme")
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as error:
        raise ValueError("malformed basic credentials") from error
    username, separator, password = decoded.partition(":")
    if not separator:
        raise ValueError("malformed basic credentials")
    return username, password


@method_decorator(csrf_exempt, name="dispatch")
class RegistryTokenView(View):
    """Token endpoint ("realm") of the container registry.

    * GET: ``docker login`` and anonymous pulls, credentials in a Basic header
      and one ``scope`` parameter per resource.
    * POST: OAuth2 password grant used by containerd for push and pull, with
      space-separated scopes.

    Credentials are checked with ``authenticate()`` after
    ``normalize_login_identifier()``, so ``docker login`` accepts the same
    usernames and emails as the login page. Failed attempts are logged by the
    ``user_login_failed`` signal in accounts. Users who still have to change
    their initial password (``password_change_required``) get no token.
    """

    http_method_names = ["get", "post"]

    def get(self, request):
        try:
            credentials = basic_auth_credentials(request)
        except ValueError:
            return token_error(401, "invalid_client", "Malformed Authorization header.")

        user = None
        if credentials is not None:
            user, error = self.authenticate_user(request, credentials[0], credentials[1])
            if error is not None:
                return error

        return self.token_response(request, user, request.GET.get("service"), request.GET.getlist("scope"))

    def post(self, request):
        if request.POST.get("grant_type") != "password":
            return token_error(400, "unsupported_grant_type", "Only the password grant is supported.")

        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        if not username or not password:
            return token_error(400, "invalid_request", "Username and password are required.")

        user, error = self.authenticate_user(request, username, password)
        if error is not None:
            return error

        return self.token_response(request, user, request.POST.get("service"), request.POST.getlist("scope"))

    def authenticate_user(self, request, identifier, password):
        """Return ``(user, None)``, or ``(None, error response)`` if the user may not get a token."""
        username = normalize_login_identifier(identifier)
        user = authenticate(request, username=username, password=password)
        if user is None:
            return None, token_error(401, "invalid_grant", "Incorrect username or password.")

        if user.password_change_required:
            # The super admin's generated password works only for changing it
            # (issue #34); the web pages enforce this with a middleware.
            logger.warning("Registry login refused, password change required: username=%s", user.username)
            return None, token_error(
                401, "invalid_grant", "Change the initial password on the website before using the registry."
            )
        return user, None

    def token_response(self, request, user, service, scope_values):
        if service and service != settings.REGISTRY_TOKEN_SERVICE:
            return token_error(400, "invalid_request", "Unknown service.")

        scopes = registry_auth.parse_scopes(scope_values)
        access, denied = registry_auth.resolve_access(user, scopes)
        username = user.username if user is not None else ""

        for scope in denied:
            logger.warning(
                "Registry access denied: username=%r scope=%r",
                username or "anonymous",
                f"{scope.type}:{scope.name}:{','.join(scope.actions)}",
            )

        try:
            body = registry_auth.issue_token(username, access)
        except (OSError, ValueError) as error:
            logger.error(
                "Registry token key cannot be loaded: path=%s error=%s",
                settings.REGISTRY_TOKEN_PRIVATE_KEY_PATH,
                error,
            )
            return token_error(503, "temporarily_unavailable", "Registry authentication is not configured.")

        logger.info(
            "Registry token issued: username=%s access=%s",
            username or "anonymous",
            ";".join(f"{item['name']}:{','.join(item['actions'])}" for item in access) or "-",
        )
        return JsonResponse(body)


@method_decorator(csrf_exempt, name="dispatch")
class RegistryEventsView(View):
    """Webhook for registry notifications: syncs the tags of pushed repositories.

    The registry sends ``Authorization: Bearer <REGISTRY_EVENTS_TOKEN>``. Valid
    requests always get 200, also when a sync fails (it is logged): the registry
    would otherwise retry the same events forever. Repeating a request is
    harmless because each sync reads the registry again.
    """

    http_method_names = ["post"]

    def post(self, request):
        expected = settings.REGISTRY_EVENTS_TOKEN
        if not expected:
            logger.error("Registry events received, but REGISTRY_EVENTS_TOKEN is not set")
            return JsonResponse({"error": "Registry events are not configured."}, status=503)

        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), expected.encode()):
            logger.warning("Registry events rejected, invalid token")
            return JsonResponse({"error": "Invalid token."}, status=401)

        try:
            paths = repositories_to_sync(json.loads(request.body))
        except (ValueError, UnicodeDecodeError) as error:
            logger.warning("Registry events rejected, malformed body: error=%s", error)
            return JsonResponse({"error": "Malformed notification."}, status=400)

        try:
            client = get_sync_client()
        except SyncNotConfiguredError as error:
            # 503 so the registry keeps the events and delivers them once fixed
            logger.warning("Registry events not synced: %s", error)
            return JsonResponse({"error": str(error)}, status=503)

        for path, pushed_at in paths.items():
            repository = registry_auth.find_repository(path)
            if repository is None:
                # Pushing to unknown paths is denied (RegistryTokenView), so this
                # is a delete event that arrives after the repository was deleted.
                logger.info("Registry event for unknown repository: path=%r", path)
                continue
            try:
                sync_repository(repository, pushed_at=pushed_at, client=client)
            except RegistryError as error:
                logger.warning(
                    "Registry unavailable, tags not synced: path=%s id=%s error=%s",
                    path,
                    repository.pk,
                    error,
                    extra={"repo_id": repository.pk},
                )
        return JsonResponse({"synced": len(paths)})
