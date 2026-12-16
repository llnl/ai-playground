"""HTTP views for the server-side card registration wizard."""

from typing import Any

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from .models import Cards, RegistrationDraft
from .registration_resources import get_registration_resource
from .registration_steps import StepControls, get_step_handler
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
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.step = kwargs["step"]
        self.draft = get_draft(request.user)
        if self.step not in STEP_SLUGS:
            return redirect("cards:registration_step", step=earliest_incomplete_step(self.draft))
        if self.step == "review":
            return redirect("cards:registration_review")
        if not can_visit(self.draft, self.step):
            return redirect("cards:registration_step", step=earliest_incomplete_step(self.draft))
        self.handler = get_step_handler(self.step)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Add current controls, navigation state, and headings."""
        context = super().get_context_data(**kwargs)
        controls = kwargs.get(
            "controls",
            self.handler.build_controls(request=self.request, draft=self.draft, bound=False),
        )
        labels = {step.slug: step.label for step in STEPS}
        if self.step == "details" and self.draft.resource_type:
            labels["details"] = f"{self.draft.get_resource_type_display()} Details"
        context.update(
            form=controls.form,
            related_formset=controls.related_formset,
            draft=self.draft,
            step=self.step,
            step_label=labels[self.step],
            navigation=step_navigation(self.draft, self.step),
            step_template=self.handler.template_name,
        )
        if self.step == "details":
            context["details_template"] = get_registration_resource(self.draft.resource_type).details_template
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
        controls: StepControls = self.handler.build_controls(request=request, draft=self.draft, bound=True)
        if not controls.is_valid():
            return self.render_to_response(self.get_context_data(controls=controls))

        self.handler.save(draft=self.draft, controls=controls)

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
        if not request.user.is_authenticated:
            return self.handle_no_permission()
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
            profile_review_groups=get_registration_resource(self.draft.resource_type).build_review_groups(self.draft),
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
