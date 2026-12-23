# Corporate Governance File Assistant

[简体中文](README.md)

A Windows application for preparing board, committee, and shareholder meeting documents. Manage company rosters, agendas, attendance, and voting, then export DOCX and ZIP files. The application interface is currently in Chinese.

## Getting started

1. Download the installer EXE, portable ZIP, or Windows server ZIP from [GitHub Releases](../../releases).
2. Create a company profile and a meeting, then enter proposals, attendance, and votes.
3. Review the generated documents before sharing. The optional AI script assistant sends selected material to the configured provider after confirmation.

Run the installer or extract the entire portable ZIP before launching. Portable installations keep data and output beside the application. For the server edition, follow the bundled setup guide, initialize the server, and open the URL shown by the startup script. Use an HTTPS reverse proxy for production browser access and bind the service to loopback.

## Backup and development

Server backups cover the database and encrypted attachments. Back up generated files separately. Stop writes before restoring and test recovery in the Windows user environment that created the backup. See the [development guide](开发项目/README.md) for source builds.

## Screenshots

![Home screen with an empty workspace](output/playwright/overview.png)

Start from the home screen to manage companies, create meetings, and reopen meeting files.

![Shareholder meeting projects](output/playwright/shareholder.png)

The shareholder meeting module has its own workflow for importing announcements, reviewing the extracted information, and generating documents.
