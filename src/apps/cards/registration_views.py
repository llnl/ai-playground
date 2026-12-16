"""HTTP views for the server-side card registration wizard."""

from typing import Any

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from .forms import (
    PROFILE_FORMS,
    OwnershipFormSet,
    RegistrationBasicForm,
    RegistrationVersionDocumentationForm,
    ToolFormSet,
    ownership_contacts_from_formset,
    ownership_initial,
    tools_from_formset,
    tools_initial,
)
from .models import Cards, RegistrationDraft
from .registration_adapters import get_registration_adapter
from .registration_wizard import (
    STEP_SLUGS,
    STEPS,
    can_visit,
    create_card_from_draft,
    earliest_incomplete_step,
    get_draft,
    mark_complete,
    step_navigation,
)

SECTION_FORMS = {
    "basic": RegistrationBasicForm,
    "version": RegistrationVersionDocumentationForm,
}

PROFILE_REVIEW_GROUPS = {
    Cards.ResourceType.AGENT: (
        ("Overview", "overview", "overview", ("agent_type", "primary_model", "framework", "deployment_mode")),
        ("Purpose & Interaction", "purpose", "standard", ("primary_purpose", "interface")),
        ("Capabilities", "capabilities", "panels", ("supported_tasks", "inputs", "outputs")),
        ("Integrations & Tool Dependencies", "integrations", "chips", ("tool_dependencies",)),
        (
            "Autonomy & Governance",
            "governance",
            "standard",
            ("autonomy_level", "human_approval_requirements", "known_limitations"),
        ),
    ),
    Cards.ResourceType.MCP_SERVER: (
        ("Connection", "connection", "standard", ("endpoint_url", "installation_instructions")),
        (
            "Implementation",
            "implementation",
            "overview",
            ("protocol_version", "transport", "deployment_mode", "authentication_method"),
        ),
        (
            "Capabilities & Requirements",
            "capabilities",
            "panels",
            ("runtime_requirements", "capabilities", "required_permissions"),
        ),
    ),
    Cards.ResourceType.SKILL: (
        ("Overview", "overview", "overview", ("skill_format", "activation_method")),
        ("Purpose", "purpose", "standard", ("purpose",)),
        (
            "Activation & Compatibility",
            "compatibility",
            "panels",
            ("trigger_phrases", "compatible_agents", "compatible_platforms", "required_context"),
        ),
        ("Inputs & Outputs", "io", "panels", ("inputs", "outputs")),
        ("Dependencies", "dependencies", "chips", ("dependencies",)),
        ("Constraints & Examples", "constraints", "panels", ("constraints", "examples")),
    ),
}


def _profile_review_groups(draft: RegistrationDraft) -> list[dict[str, Any]]:
    """Build type-specific, presentation-ready review groups."""
    profile_form = PROFILE_FORMS[draft.resource_type]()
    groups = []
    for label, slug, layout, field_names in PROFILE_REVIEW_GROUPS[draft.resource_type]:
        items = []
        for name in field_names:
            value = draft.profile_data.get(name)
            if value in (None, "", []):
                continue
            field = profile_form.fields[name]
            items.append(
                {
                    "name": name,
                    "label": field.label or name.replace("_", " ").title(),
                    "value": value,
                    "is_list": isinstance(value, list),
                    "is_prose": not isinstance(value, list) and field.widget.__class__.__name__ == "Textarea",
                }
            )
        if items:
            groups.append({"label": label, "slug": slug, "layout": layout, "items": items})

    tools = draft.related_data.get("tools", [])
    if draft.resource_type == Cards.ResourceType.MCP_SERVER and tools:
        groups.append({"label": "Tools", "slug": "tools", "layout": "tools", "tools": tools, "items": []})
    return groups


class RegistrationWizardView(LoginRequiredMixin, TemplateView):
    """Render and validate one registration section at a time."""

    template_name = "cards/registration/step.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Load the user's draft and enforce server-side step routing.

        Unknown or inaccessible steps redirect to the earliest incomplete step.
        The Review slug is handled by its dedicated view.

        Args:
            request: Current wizard request.
            *args: Positional URL arguments.
            **kwargs: URL values including the requested step slug.

        Returns:
            The normal step response or a redirect to an allowed wizard route.
        """
        self.step = kwargs["step"]
        self.draft = get_draft(request.user)
        if self.step not in STEP_SLUGS:
            return redirect("cards:registration_step", step=earliest_incomplete_step(self.draft))
        if self.step == "review":
            return redirect("cards:registration_review")
        if not can_visit(self.draft, self.step):
            return redirect("cards:registration_step", step=earliest_incomplete_step(self.draft))
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self) -> dict[str, Any]:
        """Return persisted values for the current section."""
        return {
            "basic": self.draft.basic_data,
            "details": self.draft.profile_data,
            "version": {**self.draft.version_data, **self.draft.discovery_data},
        }.get(self.step, {})

    def build_controls(self, *, bound: bool = False) -> tuple[Any, Any | None]:
        """Construct controls for the current wizard section.

        Basic and Publishing use focused forms, Ownership uses its formset, and
        Details uses the selected profile form. MCP Details also returns a tool
        formset as its related control.

        Args:
            bound: Bind controls to the current POST and files when ``True``;
                otherwise initialize them from saved draft values.

        Returns:
            The section form or formset and an optional related formset.
        """
        data = self.request.POST if bound else None
        if self.step in SECTION_FORMS:
            kwargs: dict[str, Any] = {"data": data, "initial": self.get_initial()}
            if self.step == "basic":
                kwargs["files"] = self.request.FILES if bound else None
            return SECTION_FORMS[self.step](**kwargs), None
        if self.step == "ownership":
            initial = ownership_initial(self.draft.ownership_data) or [{"owner_type": "team"}]
            return OwnershipFormSet(data, initial=initial, prefix="owners"), None

        form_class = PROFILE_FORMS[self.draft.resource_type]
        adapter = get_registration_adapter(self.draft.resource_type)
        form = form_class(data=data, initial=self.draft.profile_data, prefix=adapter.profile_prefix)
        related = None
        if self.draft.resource_type == Cards.ResourceType.MCP_SERVER:
            related = ToolFormSet(
                data,
                initial=tools_initial(self.draft.related_data.get("tools", [])),
                prefix="tools",
            )
        return form, related

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Add current controls, navigation state, and headings."""
        context = super().get_context_data(**kwargs)
        form, related_formset = kwargs.get("controls", self.build_controls())
        labels = {step.slug: step.label for step in STEPS}
        if self.step == "details" and self.draft.resource_type:
            labels["details"] = f"{self.draft.get_resource_type_display()} Details"
        context.update(
            form=form,
            related_formset=related_formset,
            draft=self.draft,
            step=self.step,
            step_label=labels[self.step],
            navigation=step_navigation(self.draft, self.step),
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Validate, persist, and navigate from the current section.

        Invalid controls re-render without updating the draft. Valid controls
        replace only their section data and mark the section complete. Changing
        resource type clears incompatible profile and related data.

        Args:
            request: POST containing section values and navigation intent.
            *args: Positional URL arguments.
            **kwargs: URL values including the current step slug.

        Returns:
            A rendered response with errors, or a redirect after a valid save.
        """
        form, related = self.build_controls(bound=True)
        valid = form.is_valid()
        if related is not None:
            valid = related.is_valid() and valid
        if not valid:
            return self.render_to_response(self.get_context_data(controls=(form, related)))

        if self.step == "basic":
            old_type = self.draft.resource_type
            new_type = form.cleaned_data["resource_type"]
            self.draft.basic_data = {
                key: value for key, value in form.cleaned_data.items() if key not in {"resource_type", "logo"}
            }
            if form.cleaned_data.get("logo"):
                self.draft.logo = form.cleaned_data["logo"]
            if old_type and old_type != new_type:
                self.draft.profile_data = {}
                self.draft.related_data = {}
                self.draft.completed_steps = [slug for slug in self.draft.completed_steps if slug != "details"]
            self.draft.resource_type = new_type
        elif self.step == "details":
            self.draft.profile_data = dict(form.cleaned_data)
            self.draft.related_data = {"tools": tools_from_formset(related)} if related is not None else {}
        elif self.step == "ownership":
            self.draft.ownership_data = ownership_contacts_from_formset(form)
        elif self.step == "version":
            self.draft.version_data = {
                key: value for key, value in form.cleaned_data.items() if key not in {"domain", "tags"}
            }
            self.draft.discovery_data = {
                "domain": form.cleaned_data["domain"],
                "tags": form.cleaned_data["tags"],
            }

        mark_complete(self.draft, self.step)
        self.draft.save()
        target = request.POST.get("target_step")
        if target in STEP_SLUGS and can_visit(self.draft, target):
            if target == "review":
                return redirect("cards:registration_review")
            return redirect("cards:registration_step", step=target)
        current_index = [step.slug for step in STEPS].index(self.step)
        next_step = STEPS[current_index + 1].slug
        if next_step == "review":
            return redirect("cards:registration_review")
        return redirect("cards:registration_step", step=next_step)


class RegistrationReviewView(LoginRequiredMixin, TemplateView):
    """Review a complete draft and create it only after confirmation."""

    template_name = "cards/registration/review.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Redirect incomplete drafts to their earliest required section."""
        self.draft = get_draft(request.user)
        incomplete = earliest_incomplete_step(self.draft)
        if incomplete != "review":
            return redirect("cards:registration_step", step=incomplete)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Expose all draft sections and navigation."""
        context = super().get_context_data(**kwargs)
        context.update(
            draft=self.draft,
            navigation=step_navigation(self.draft, "review"),
            profile_review_groups=_profile_review_groups(self.draft),
            status_label=dict(Cards.Status.choices).get(self.draft.version_data.get("status"), ""),
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Handle review navigation or confirmed aggregate creation.

        Creation requires ``confirm=create``. Validation failures leave the
        draft intact; a successful write deletes it and redirects to the card.

        Args:
            request: Review POST containing an edit target or confirmation.
            *args: Positional URL arguments.
            **kwargs: Keyword URL arguments.

        Returns:
            An edit redirect, review response with errors, or card redirect.
        """
        target = request.POST.get("target_step")
        if target in STEP_SLUGS and target != "review":
            return redirect("cards:registration_step", step=target)
        if request.POST.get("confirm") != "create":
            return self.render_to_response(self.get_context_data())
        try:
            card = create_card_from_draft(self.draft)
        except ValidationError as error:
            return self.render_to_response(self.get_context_data(creation_error=error))
        self.draft.delete()
        return redirect(card)


class RegistrationCancelView(LoginRequiredMixin, View):
    """Explicitly discard the authenticated user's current draft."""

    def post(self, request: HttpRequest) -> HttpResponse:
        """Delete only the requesting user's draft."""
        RegistrationDraft.objects.filter(owner=request.user).delete()
        return redirect("cards:card_all")
