{% load costs url %}
{% if challenge.active_consumed_capacity_reservation_percent_remaining %}
We would like to inform you that more than {{ percent_threshold }}%
of the budget for {{ invoice.get_payment_type_display }} invoice {{ invoice_name }}
of the {{ challenge.short_name }} challenge has been used.

Your challenge still has {{ challenge.active_consumed_capacity_reservation_percent_remaining }}%
of its total budget available and participants can still make submissions.

Your challenge's remaining total budget is {{ challenge.available_capacity_reservation_euro_millicents|millicents_to_euro }}.
{% else %}
Your challenge has now consumed its entire budget and **participants can no longer make submissions**.
{% endif %}

For more information please see the [challenge's invoice page]({% url 'invoices:list' challenge_short_name=challenge.short_name %}) or reply to this email.
