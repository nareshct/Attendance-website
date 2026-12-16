import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet, ReadOnlyModelViewSet

from audit.services import log_action
from config.permissions import IsAdmin, IsClient, IsTrainer

from .invoice_pdf import render_invoice_pdf
from .models import BillingCycle, ClientInvoice, CycleRevenueSnapshot, Payout
from .serializers import BillingCycleSerializer, ClientInvoiceSerializer, PayoutSerializer
from .services import (
    calculate_client_invoices_for_cycle,
    calculate_payouts_for_cycle,
    client_current_cycle_totals,
    client_invoices_with_carried_forward,
    compute_admin_alerts,
    current_cycle_summary,
    current_payouts_for_cycle,
    cycle_revenue_totals,
    get_or_create_cycle,
    payouts_with_carried_forward,
    send_payout_paid_email,
    snapshot_cycle_revenue,
)


class BillingCycleViewSet(ModelViewSet):
    queryset = BillingCycle.objects.all().order_by('-cycle_start')
    serializer_class = BillingCycleSerializer
    permission_classes = [IsAdmin]
    # No DELETE — cycles are only ever closed (see close below), never hard-deleted, so
    # the Payout/ClientInvoice/CycleRevenueSnapshot history tied to them can never be lost.
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']
    # PayoutsPage/ReportsPage fetch this whole list to populate a cycle picker/dropdown,
    # not a "Load more" table — pagination doesn't fit that UX. Unlike per-class records
    # (Attendance, AttendanceRequest), a cycle is a fixed calendar construct capped at 2
    # per month, so unlike those, unpaginated here never becomes a real problem: even 40
    # years of operation is under 1,000 rows.
    pagination_class = None

    @action(detail=False, methods=['post'])
    def generate_current(self, request):
        cycle, created = get_or_create_cycle()
        return Response(BillingCycleSerializer(cycle).data, status=201 if created else 200)

    @action(detail=True, methods=['post'])
    def close(self, request, pk=None):
        self.get_object()  # 404 if missing, runs the standard permission checks

        # Locked for the duration of this transaction so two concurrent "close" clicks
        # can't both pass the status check before either writes 'closed' — see
        # attendance/views.py's classes_completed fix for the same pattern.
        with transaction.atomic():
            cycle = BillingCycle.objects.select_for_update().get(pk=pk)
            if cycle.status != 'open':
                return Response({'detail': f'Cycle is already {cycle.status}.'}, status=400)

            calculate_payouts_for_cycle(cycle)
            calculate_client_invoices_for_cycle(cycle)
            snapshot_cycle_revenue(cycle)
            cycle.status = 'closed'
            cycle.save(update_fields=['status'])
        log_action(request.user, 'billing_cycle_close', str(cycle))
        return Response(BillingCycleSerializer(cycle).data)

    @action(detail=True, methods=['post'])
    def reopen(self, request, pk=None):
        """Undo a mistaken close() — only while nothing it generated has been
        acted on yet (a paid/cancelled payout or a received invoice would be
        lost). Safe to do regardless of how long ago the cycle closed: every
        "what's the current cycle" computation elsewhere in this app
        (current_cycle_summary, current_payouts_for_cycle, get_or_create_cycle)
        is driven by today's date, never by which cycle happens to have
        status='open' — so reopening an old cycle can't collide with today's
        live one. Deletes the Payout/ClientInvoice/CycleRevenueSnapshot rows
        close() generated, so a later close() recomputes them fresh from
        Attendance instead of leaving stale rows for a trainer/client who no
        longer has any activity in the (possibly since-edited) cycle.
        """
        with transaction.atomic():
            cycle = BillingCycle.objects.select_for_update().get(pk=pk)
            if cycle.status != 'closed':
                return Response({'detail': f'Cycle is {cycle.status}, not closed.'}, status=400)

            if Payout.objects.filter(cycle=cycle).exclude(paid_status='pending').exists():
                return Response(
                    {'detail': 'Some payouts for this cycle are already paid or cancelled — reopening would lose that record. Reconcile manually instead.'},
                    status=400,
                )
            if ClientInvoice.objects.filter(cycle=cycle).exclude(status='pending').exists():
                return Response(
                    {'detail': 'Some invoices for this cycle are already marked received — reopening would lose that record. Reconcile manually instead.'},
                    status=400,
                )

            Payout.objects.filter(cycle=cycle).delete()
            ClientInvoice.objects.filter(cycle=cycle).delete()
            CycleRevenueSnapshot.objects.filter(cycle=cycle).delete()
            cycle.status = 'open'
            cycle.save(update_fields=['status'])
        log_action(request.user, 'billing_cycle_reopen', str(cycle))
        return Response(BillingCycleSerializer(cycle).data)

    @action(detail=True, methods=['get'])
    def current_payouts(self, request, pk=None):
        """Live per-trainer payout preview for this (still-open) cycle — see
        current_payouts_for_cycle()."""
        cycle = self.get_object()
        return Response(current_payouts_for_cycle(cycle))


class ClientInvoiceViewSet(ReadOnlyModelViewSet):
    queryset = ClientInvoice.objects.select_related('client', 'cycle').order_by('-cycle__cycle_start')
    serializer_class = ClientInvoiceSerializer
    permission_classes = [IsAdmin]

    def get_queryset(self):
        qs = super().get_queryset()
        client_id = self.request.query_params.get('client')
        cycle_id = self.request.query_params.get('cycle')
        if client_id:
            qs = qs.filter(client_id=client_id)
        if cycle_id:
            qs = qs.filter(cycle_id=cycle_id)
        return client_invoices_with_carried_forward(qs)

    @action(detail=True, methods=['post'])
    def mark_received(self, request, pk=None):
        self.get_object()  # 404 if missing, runs the standard permission checks

        # Locked for the duration of this transaction so two concurrent "mark received"
        # clicks can't both pass the status check before either writes — see
        # BillingCycleViewSet.close() for the same pattern. Without this, both would
        # write 'received' and both would log_action, leaving a duplicate audit entry
        # for one real payment (no double money movement — status is just a flag — but
        # a misleading audit trail).
        with transaction.atomic():
            invoice = ClientInvoice.objects.select_related('client', 'cycle').select_for_update().get(pk=pk)
            if invoice.status == 'received':
                return Response({'detail': 'Invoice is already marked as received.'}, status=400)
            invoice.status = 'received'
            invoice.save(update_fields=['status'])
        log_action(
            request.user, 'invoice_mark_received',
            f'{invoice.client.company_name} — {invoice.cycle}', f'₹{invoice.total_amount}',
        )
        return Response(ClientInvoiceSerializer(invoice).data)

    @action(detail=True, methods=['get'])
    def pdf(self, request, pk=None):
        invoice = self.get_object()
        pdf_bytes = render_invoice_pdf(invoice)

        slug = re.sub(r'[^A-Za-z0-9]+', '-', invoice.client.company_name).strip('-').lower()
        filename = f'invoice-{slug}-{invoice.cycle.cycle_start}.pdf'

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MyClientInvoiceViewSet(ReadOnlyModelViewSet):
    """Client-facing: their own invoices only — same shape as ClientInvoiceViewSet,
    scoped to request.user.client instead of admin's ?client= convenience filter."""

    serializer_class = ClientInvoiceSerializer
    permission_classes = [IsClient]

    def get_queryset(self):
        qs = ClientInvoice.objects.select_related('client', 'cycle').filter(
            client=self.request.user.client
        ).order_by('-cycle__cycle_start')
        return client_invoices_with_carried_forward(qs)

    @action(detail=True, methods=['get'])
    def pdf(self, request, pk=None):
        # get_queryset above already scopes to this client's own invoices, so another
        # client's invoice id 404s here rather than ever reaching render_invoice_pdf.
        invoice = self.get_object()
        pdf_bytes = render_invoice_pdf(invoice)

        slug = re.sub(r'[^A-Za-z0-9]+', '-', invoice.client.company_name).strip('-').lower()
        filename = f'invoice-{slug}-{invoice.cycle.cycle_start}.pdf'

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MyClientCurrentCycleView(APIView):
    """Client-facing: their own live current-cycle billing. Deliberately NOT a thin
    wrapper around ClientViewSet.earnings — that response includes trainer_cost/
    our_earning (the business's own profit margin on this client), which must never
    reach the client themselves. Only revenue-side fields (what they're billed) are
    included here.

    Also includes open_cycles — every one of this client's still-open cycles (not
    just today's), newest first, same reasoning as ClientViewSet.earnings: an older
    cycle left open when nobody closed it before the next one started would otherwise
    silently vanish from the client's own invoices page. The flat fields above stay
    aimed at today's cycle specifically (ClientDashboard.jsx's hero tile), so existing
    consumers of this endpoint are unaffected.
    """

    permission_classes = [IsClient]

    def get(self, request):
        client = request.user.client
        # Guarantees today's cycle exists as a row even if nothing has touched it yet
        # today — client_current_cycle_totals(client) (no cycle= arg) below does this
        # implicitly for the flat fields, but open_cycles is queried by hand so it
        # needs the same guarantee made explicit.
        get_or_create_cycle()
        current = client_current_cycle_totals(client)
        pending_amount = ClientInvoice.objects.filter(
            client=client, status='pending', cycle__status='closed',
        ).aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00')

        # Newest first — today's cycle always has the latest cycle_start of any open
        # cycle (a stale, never-closed one is always older), so this keeps it pinned
        # to the top with any forgotten older cycles trailing after it.
        open_cycles = BillingCycle.objects.filter(status='open').order_by('-cycle_start')
        open_cycle_rows = []
        for oc in open_cycles:
            totals = client_current_cycle_totals(client, cycle=oc)
            open_cycle_rows.append({
                'cycle_start': totals['cycle_start'],
                'cycle_end': totals['cycle_end'],
                'current_classes': totals['total_classes'],
                'current_cycle_billed': totals['total_revenue'],
                'carried_forward_amount': totals['carried_forward_amount'],
                'carried_forward_count': totals['carried_forward_count'],
            })

        return Response({
            'cycle_start': current['cycle_start'],
            'cycle_end': current['cycle_end'],
            'current_classes': current['total_classes'],
            'current_cycle_billed': current['total_revenue'],
            'carried_forward_amount': current['carried_forward_amount'],
            'carried_forward_count': current['carried_forward_count'],
            'pending_amount': pending_amount,
            'billed_to_client': current['total_revenue'] + pending_amount,
            'open_cycles': open_cycle_rows,
        })


class MyClientBillingHistoryView(APIView):
    """Client-facing: per-cycle classes/revenue for the last N cycles (chronological),
    for a trend chart — same shape as ClientViewSet.earnings_history but with
    our_earning (our profit margin) dropped, for the same reason as
    MyClientCurrentCycleView above."""

    permission_classes = [IsClient]

    def get(self, request):
        client = request.user.client
        limit_param = request.query_params.get('limit', '12')
        if not limit_param.isdigit():
            raise DRFValidationError({'limit': 'Invalid limit — must be a positive integer.'})
        limit = int(limit_param)

        cycles = list(BillingCycle.objects.order_by('-cycle_start')[:limit])
        cycles.reverse()

        history = []
        for cycle in cycles:
            # client_current_cycle_totals works for any cycle you pass it, not just the
            # live "current" one — and unlike client_totals(), it folds in any
            # ClientInvoiceAdjustment already assigned to this cycle (a late-approved
            # class carried forward from an earlier, already-closed cycle). Using
            # client_totals() directly for closed cycles here would under-report any
            # cycle that received a carried-forward adjustment, out of step with the
            # real ClientInvoice.total_amount that was actually sent for it.
            totals = client_current_cycle_totals(client, cycle=cycle)
            history.append({
                'cycle_start': cycle.cycle_start,
                'cycle_end': cycle.cycle_end,
                'status': cycle.status,
                'total_classes': totals['total_classes'],
                'total_revenue': totals['total_revenue'],
            })
        return Response(history)


class PayoutViewSet(ReadOnlyModelViewSet):
    queryset = Payout.objects.select_related('trainer', 'cycle').order_by('-cycle__cycle_start')
    serializer_class = PayoutSerializer
    permission_classes = [IsAdmin]

    def get_queryset(self):
        qs = super().get_queryset()
        trainer_id = self.request.query_params.get('trainer')
        cycle_id = self.request.query_params.get('cycle')
        if trainer_id:
            qs = qs.filter(trainer_id=trainer_id)
        if cycle_id:
            qs = qs.filter(cycle_id=cycle_id)
        return payouts_with_carried_forward(qs)

    @action(detail=True, methods=['post'])
    def mark_paid(self, request, pk=None):
        self.get_object()  # 404 if missing, runs the standard permission checks

        # See ClientInvoiceViewSet.mark_received for why this is locked.
        with transaction.atomic():
            payout = Payout.objects.select_related('trainer', 'cycle').select_for_update().get(pk=pk)
            if payout.paid_status != 'pending':
                return Response({'detail': f'Payout is already {payout.paid_status}.'}, status=400)
            payout.paid_status = 'paid'
            payout.save(update_fields=['paid_status'])
        log_action(
            request.user, 'payout_mark_paid',
            f'{payout.trainer.name} — {payout.cycle}', f'₹{payout.total_amount}',
        )
        send_payout_paid_email(payout)
        return Response(PayoutSerializer(payout).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        self.get_object()  # 404 if missing, runs the standard permission checks

        # See ClientInvoiceViewSet.mark_received for why this is locked.
        with transaction.atomic():
            payout = Payout.objects.select_related('trainer', 'cycle').select_for_update().get(pk=pk)
            if payout.paid_status != 'pending':
                return Response({'detail': f'Payout is already {payout.paid_status}.'}, status=400)
            payout.paid_status = 'cancelled'
            payout.save(update_fields=['paid_status'])
        log_action(
            request.user, 'payout_cancel',
            f'{payout.trainer.name} — {payout.cycle}', f'₹{payout.total_amount}',
        )
        return Response(PayoutSerializer(payout).data)


class MyEarningsView(ListAPIView):
    """Trainer-facing: their own payout history."""

    serializer_class = PayoutSerializer
    permission_classes = [IsTrainer]

    def get_queryset(self):
        qs = Payout.objects.select_related('cycle', 'trainer').filter(
            trainer=self.request.user.trainer
        ).order_by('-cycle__cycle_start')
        cycle_id = self.request.query_params.get('cycle')
        if cycle_id:
            qs = qs.filter(cycle_id=cycle_id)
        return payouts_with_carried_forward(qs)


class CycleRevenueView(APIView):
    """Admin-facing: B2B + B2C revenue, trainer cost, and profit for a single
    billing cycle — powers the dashboard's cycle revenue card and is what the
    admin/owners use to work out that cycle's profit share. Defaults to the
    current in-progress cycle; pass ?cycle=<id> for a past one.

    Profit per side is revenue minus the trainer cost *of that side's own
    classes* — e.g. a B2B client billed at ₹200/class whose trainer is paid
    ₹100/class nets ₹100 profit; a B2C parent billed at ₹300/class on the same
    trainer's ₹100/class rate nets ₹200. Trainer payouts themselves are never
    split by B2B/B2C (see trainer_totals_for_range) — this view only splits the
    cost back out afterwards, for reporting. See cycle_revenue_totals() for how
    a closed cycle stays frozen against later rate changes.
    """

    permission_classes = [IsAdmin]

    def get(self, request):
        cycle_id = request.query_params.get('cycle')
        if cycle_id:
            try:
                cycle = BillingCycle.objects.get(pk=cycle_id)
            except BillingCycle.DoesNotExist:
                return Response({'detail': 'Cycle not found.'}, status=404)
        else:
            cycle, _ = get_or_create_cycle()

        return Response(cycle_revenue_totals(cycle))


class CycleRevenueHistoryView(APIView):
    """Admin-facing: the same B2B/B2C revenue/profit breakdown as
    CycleRevenueView, for every billing cycle (most recent first) — powers the
    dashboard's revenue-by-cycle history list. Pass ?limit=N to cap it.

    Capped at DEFAULT_LIMIT when the caller doesn't pass one — a new cycle is
    created roughly every two weeks and never deleted, so an uncapped query
    here grows forever and gets a little slower on every dashboard load.
    """

    permission_classes = [IsAdmin]
    DEFAULT_LIMIT = 60  # ~2.5 years of cycles — comfortably past anything a dashboard needs at a glance

    def get(self, request):
        cycles = BillingCycle.objects.order_by('-cycle_start')
        limit = request.query_params.get('limit')
        if limit:
            try:
                limit = int(limit)
            except ValueError:
                return Response({'detail': 'limit must be a number.'}, status=400)
        else:
            limit = self.DEFAULT_LIMIT
        cycles = cycles[:limit]
        return Response([cycle_revenue_totals(cycle) for cycle in cycles])


class MyCurrentCycleView(APIView):
    """Trainer-facing: live totals for the in-progress cycle, ahead of it being closed
    into a Payout.

    Also includes open_cycles — every one of this trainer's still-open cycles (not
    just today's), newest first, same reasoning as TrainerViewSet.current_cycle: an
    older cycle left open when nobody closed it before the next one started would
    otherwise silently vanish from the trainer's own earnings page. The flat fields
    above stay aimed at today's cycle specifically (TrainerDashboard.jsx's hero tile
    and the class-list toggle), so existing consumers of this endpoint are unaffected.
    """

    permission_classes = [IsTrainer]

    def get(self, request):
        trainer = request.user.trainer
        current = current_cycle_summary(trainer)
        # Newest first — today's cycle always has the latest cycle_start of any open
        # cycle (a stale, never-closed one is always older), so this keeps it pinned
        # to the top with any forgotten older cycles trailing after it.
        open_cycles = BillingCycle.objects.filter(status='open').order_by('-cycle_start')
        current.update(open_cycles=[current_cycle_summary(trainer, cycle=c) for c in open_cycles])
        return Response(current)


class AdminAlertsView(APIView):
    """Admin-facing: things needing attention right now — overdue B2B invoices
    and B2C installments that have reached their due milestone but are still
    unpaid. Computed live on every request rather than stored, the same way
    "current cycle" figures are elsewhere in the app — there's no scheduler in
    this project to generate notifications ahead of time, so this just
    re-derives the current state each time it's viewed.
    """

    permission_classes = [IsAdmin]

    def get(self, request):
        return Response(compute_admin_alerts())
