API reference
=============

Every name below is also importable from :mod:`pycftc` itself
(``from pycftc import CotClient``).

Client (``pycftc.client``)
--------------------------

.. autoclass:: pycftc.client.CotClient
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, retry_policy,
      logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent, announce_each_attempt, default_connect_timeout,
      rate_limits, session_headers, adapter_retry_args, retry_methods,
      adapter_raise_on_status, retry_class, refused_statuses,
      throttle_redirects, caller_session, key_repr_name,
      chain_transport_cause, session_user_agent, live_retry_policy,
      give_up_on_last, announce_retry_kinds

Reports (``pycftc.reports``)
----------------------------

.. autoclass:: pycftc.reports.Dataset
   :no-members:

``pycftc.DATASETS`` maps the table keys (``legacy``, ``legacy_combined``,
``disaggregated``, ``disaggregated_combined``, ``tff``, ``tff_combined``,
``supplemental``) to their :class:`~pycftc.reports.Dataset`.

.. data:: pycftc.reports.REPORTS

   The report families: ``legacy``, ``disaggregated``, ``tff`` and
   ``supplemental``. With ``combined=True`` a family name picks its futures
   and options combined table.

Field names (``pycftc.fields``)
-------------------------------

.. autofunction:: pycftc.fields.parse_field

.. autoclass:: pycftc.fields.Field
   :no-members:

.. data:: pycftc.fields.UNITS

   The unit of each measure: ``contracts``, ``percent`` or ``traders``.

Constants
---------

.. data:: pycftc.client.BASE_URL

   Root of the Public Reporting Environment, ``https://publicreporting.cftc.gov``.

.. data:: pycftc.reports.DATE_COLUMN

   ``report_date_as_yyyy_mm_dd``, the report date of the wide frames.

.. data:: pycftc.reports.CODE_COLUMN

   ``cftc_contract_market_code``, the market code of the wide frames.

.. data:: pycftc.reports.NAME_COLUMN

   ``market_and_exchange_names``, the market name of the wide frames.

.. data:: pycftc.client.TOKEN_ENVS

   ``CFTC_APP_TOKEN`` and ``SODA_APP_TOKEN``, read in that order for an
   optional Socrata app token.

Helper modules
--------------

These modules hold the client's pure helpers (no HTTP); their functions are
private.

.. automodule:: pycftc.query

.. automodule:: pycftc.frames

.. automodule:: pycftc.labels

.. automodule:: pycftc.incremental

Command line (``pycftc.cli``)
-----------------------------

.. autofunction:: pycftc.cli.cli

.. autofunction:: pycftc.cli.main
