API reference
=============

Client
------

.. autoclass:: pycftc.CotClient
   :members:
   :undoc-members:
   :show-inheritance:

Cache
-----

.. data:: pycftc.DEFAULT_CACHE_DIR

   Default ``cache_dir``: cache in ``~/.cache/pycftc``.

   The home directory is resolved when the client is constructed, not at import.
   Pass ``cache_dir=None`` (or ``""``) instead to turn the on-disk cache off.
   The sentinel comes from `wrapkit <https://github.com/hmorao95/wrapkit>`_.

Reports
-------

.. autoclass:: pycftc.Dataset
   :no-members:

``pycftc.DATASETS`` maps the table keys (``legacy``, ``legacy_combined``,
``disaggregated``, ``disaggregated_combined``, ``tff``, ``tff_combined``,
``supplemental``) to their :class:`~pycftc.Dataset`.

.. data:: pycftc.REPORTS

   The report families: ``legacy``, ``disaggregated``, ``tff`` and
   ``supplemental``. With ``combined=True`` a family name picks its futures
   and options combined table.

Field names
-----------

.. autofunction:: pycftc.parse_field

.. autoclass:: pycftc.Field
   :no-members:

.. data:: pycftc.UNITS

   The unit of each measure: ``contracts``, ``percent`` or ``traders``.

Constants
---------

.. data:: pycftc.BASE_URL

   Root of the Public Reporting Environment, ``https://publicreporting.cftc.gov``.

.. data:: pycftc.DATE_COLUMN

   ``report_date_as_yyyy_mm_dd``, the report date of the wide frames.

.. data:: pycftc.CODE_COLUMN

   ``cftc_contract_market_code``, the market code of the wide frames.

.. data:: pycftc.NAME_COLUMN

   ``market_and_exchange_names``, the market name of the wide frames.

.. data:: pycftc.TOKEN_ENVS

   ``CFTC_APP_TOKEN`` and ``SODA_APP_TOKEN``, read in that order for an
   optional Socrata app token.

Command line
------------

.. autofunction:: pycftc.main
