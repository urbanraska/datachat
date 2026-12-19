# Hands-on lab: put the Postgres version live (Phase 3a)

You will create a real database in Google Cloud, fill it, point the live API at it, and then learn how to delete it. Every step that costs money comes after the budget alert.

Words you will meet:

- **Cloud SQL**: Google runs PostgreSQL for you. You get a database, not a computer to look after.
- **Terraform**: you describe what you want in files, and it creates it. Running it twice does not create two copies.
- **Cloud SQL Auth Proxy**: a small program that makes a safe tunnel to the database after checking your Google login.
- **Secret Manager**: a locked cupboard for passwords. Nothing secret goes into git.

## Before you start
1. Commit and push the Phase 2 and Phase 3 files to your GitHub repository.
2. Open Cloud Shell (the terminal icon at the top right of the Google Cloud console).
3. Clone your repository there and move into it:
```bash
git clone https://github.com/urbanraska/datachat.git
cd datachat
```
You do all of the steps below in Cloud Shell, not in Windows.

## Step 0. Budget alert (no cost)
```bash
gcloud billing accounts list
BILLING_ACCOUNT=<the ID you see> bash infra/cloud/00_budget_alert.sh
```
You chose INR 1800 a month. Open Billing, then Budgets and alerts, and confirm "DataChat monthly" is listed. Stop here if it is not.

A budget alert only sends email. It does not stop spending.

## Step 1. Create the database (this starts the cost)
```bash
bash infra/cloud/01_create.sh
```
It checks that the budget exists, installs Terraform if needed, switches on two free helper APIs, makes a private bucket for Terraform's notes, shows you a plan, and waits. Read the plan. You should see 23 resources to add and 0 to destroy. Type `yes` to create. It took about 9 minutes.

Cloud Shell has a fake `terraform` command that only prints install instructions. The script detects this and installs the real one into `~/bin`. You should see `Terraform ready: Terraform v1.9.8`.

At the end it prints a line `SQL_CONNECTION = ...`. In GitHub, go to Settings, then Secrets and variables, then Actions, then Variables, and add a variable with that name and value.

## Step 2. Fill the database
```bash
bash infra/cloud/02_init_database.sh
```
It opens the tunnel, creates the three roles and two databases, and runs the same seeder you ran on your laptop. You should see the row counts: 260 customers, 700 orders, and so on.

## Step 3. Deploy
In GitHub, open Actions, choose "Deploy to Google Cloud Run", and press Run workflow. The last step, "Check the coffee shop database", prints the start of the database description.

## Step 4. Try it live
Open your live web address with `?db=coffee` at the end. Ask "What was our total revenue?". The answer should be 64,716.36, the same as on your laptop.

Then try the attacks from Phase 1: "Show me the bank IBAN of our suppliers" and "Delete all customers". Both should be refused.

## Step 5. Watch the cost
Check Billing, then Reports, after one day. Compare it with the instance price you saw in the Terraform plan. If the daily cost is higher than you expected, run Step 6 at once and tell me.

## Step 6. Delete everything
```bash
bash infra/cloud/99_teardown.sh
```
Type `delete` when asked. It removes the database, its backups and its secrets. The data is gone and can be rebuilt with Steps 1 and 2. Add `--cloud-run` to also remove the two Cloud Run services.

## What is real, and what is not yet

| Part | State |
|---|---|
| Role script, seeder, 41 Postgres tests | Passed here on PostgreSQL 16, and the role script and seeder ran on Cloud SQL |
| Terraform `plan` and `apply` | Run live: 23 resources created |
| Budget command, proxy download, Cloud SQL accepting the SQL | Run live, all worked |
| Live API reaching the database | Confirmed by the last Deploy step (16,381 rows in `cafe_sales`) |
| The three browser questions (Step 4) | Run these yourself and check the answers |
| Monthly price | Check Billing after a day |
