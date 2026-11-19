# TecForte workflow fixes

Updated files:
- core/templates/core/TecForte.html
- core/templates/core/TecForte_Application.html
- core/views.py
- core/application_pdf.py

What changed:
1. TecForte form submission now has a real server-rendered Submit Application button inside the form. It does not depend on JavaScript to create the only submit control.
2. The existing six-tab navigation and Previous/Next controls remain in place.
3. The POST handler saves TecForte responses under `tecforte_application`; legacy root-level submissions remain readable.
4. The received application view maps the TecForte form field names to the existing summary cards and also lists every non-empty saved response, including repeated academic/skills/reference rows.
5. HR company fallback recognizes TecForte when an HR profile has no explicit company name.
6. PDF download now uses a TecForte-specific ReportLab layout and includes TecForte field values and uploaded documents rather than the Macro Kiosk PDF layout.

Validation performed:
- Python syntax compilation passed for core/views.py and core/application_pdf.py.
- TecForte form inspection: 6 tab panels, 138 named controls, no missing names, no duplicate field names, one final submit control, and no nested forms.
- A sample TecForte PDF was generated and text-checked for sample values.
- A full Django runtime check was not run in this environment because Django is not installed in the active Python runtime. Run `python manage.py check` and a real candidate-to-HR workflow test in the project's configured environment before production deployment.

No database migration is required.
