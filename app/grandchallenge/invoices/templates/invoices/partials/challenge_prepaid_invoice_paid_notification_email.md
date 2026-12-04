We are pleased to let you know that we have received payment for a prepaid invoice for your challenge {{ invoice.challenge.short_name }}.

**Invoice details:**

- Amount: {{ invoice.total_reservation_euros }} Euro
- Base contribution: {{ invoice.support_reservation_euros }} Euro
- Capacity reservation: {{ invoice.capacity_reservation_euros }} Euro

{% if invoice.capacity_reservation_euros > 0 %}
With this payment, a budget of {{ invoice.capacity_reservation_euros }} Euro has become available for your challenge.
You can now use this budget to process submissions.
{% endif %}

If you have any questions about your budget or invoices, please do not hesitate to reach out.
