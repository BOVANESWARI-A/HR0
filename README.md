# Stalwart HR / Candidate Management

This package contains the Django project under `HRAPP-Updated/HRR1`. The supported employment application forms are **Macro Kiosk** and **InsiteMy**. Legacy legacy-company workflows have been removed.

## Windows setup

From the directory containing `manage.py`:

```powershell
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py check
python manage.py test core
python manage.py runserver
```

Configure PostgreSQL through `.env` (or `DATABASE_URL`). Do not delete or reset an existing database. `.env.example` contains the configuration shape; keep real secrets in your local `.env`.

## InsiteMy / Macro Kiosk access sharing

Candidate document/application access approvals are stored on the application access-request record. Any authorized HR account belonging to the same company sees the same approved, pending, or denied decision. A duplicate request is not created for an application that already has an approval decision.

## Archive

HR/authorized users can archive a submitted application from Received Applications. Archived applications remain in the database, files, and audit history. Use **Archived Applications** to view them and **Unarchive** to restore them to the active list.

## Targeted cleanup for InsiteMy applications 117, 120 and 113

The delivery package does **not** connect to or modify your production PostgreSQL database. Use the included management command only after confirming the three IDs are the intended InsiteMy records:

```powershell
python manage.py cleanup_insitemy_applications --ids 117 120 113 --confirm
```

The command verifies that each target exists and belongs to the `InsiteMy` company before deleting it inside a transaction. It refuses to delete a non-InsiteMy application or an ID outside the requested list. Related records that use Django `CASCADE` relationships (invitation, files, access requests, notifications, audit history, feedback) are removed according to the existing foreign-key definitions; candidate and company records are not deleted.

## Testing limitations

The project can be syntax-checked and Django-tested locally. A live PostgreSQL integration test requires your existing database credentials and data, and SMTP integration requires your mail credentials, so those external services should be verified on the Windows installation rather than embedded in this ZIP.
