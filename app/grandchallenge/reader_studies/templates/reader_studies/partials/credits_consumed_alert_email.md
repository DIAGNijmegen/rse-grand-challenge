{% load url %}
{% if reader_study.credits_remaining %}
We would like to inform you that more than {{ percent_threshold }}%
of the credits for the {{ reader_study.title }} reader study have been used.
{% else %}
The {{ reader_study.title }} reader study has now consumed all of its credits
and **can no longer be launched**.
{% endif %}

Credits used: {{ reader_study.credits_consumed|default_if_none:"-" }}
Credits remaining: {{ reader_study.credits_remaining|default_if_none:"-" }}
Total credits: {{ reader_study.max_credits|default_if_none:"-" }}

To get new credits for your reader study, please contact support at
[{{ support_email }}](mailto:{{ support_email }}).

For more information please see the
[usage overview of your reader study]({% url 'reader-studies:usage' slug=reader_study.slug %}).
