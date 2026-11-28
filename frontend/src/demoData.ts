// Invented data used only by the "Run demo" card. Every figure is made up so answers can be checked against it.
export const DEMO_FILENAME = 'demo_pricing_comparison.txt'

export const DEMO_DOC = `Analytics Vendor Pricing Comparison (fictional demo data)

1. Northwind Analytics
Northwind Analytics sells a business-intelligence platform. Billing is per user per month in US dollars.
Starter plan: 29 USD per user per month. Includes 3 dashboards, CSV export, email support, 5 GB storage.
Growth plan: 59 USD per user per month. Includes 25 dashboards, scheduled reports, API access, 50 GB storage.
Scale plan: 99 USD per user per month. Includes unlimited dashboards, single sign-on (SSO), audit logs, 500 GB storage, 99.9 percent uptime SLA.
Annual billing gives a 15 percent discount on every Northwind plan. Northwind offers a 14-day free trial on Starter and Growth only. There is no free trial for Scale. Minimum contract for Scale is 10 users.

2. Contoso Insights
Contoso Insights is an analytics and reporting product. Billing is per user per month in US dollars.
Basic plan: 19 USD per user per month. Includes 1 workspace, 10 dashboards, community support, 2 GB storage.
Team plan: 49 USD per user per month. Includes unlimited dashboards, advanced reporting, single sign-on (SSO), 100 GB storage.
Enterprise plan: 129 USD per user per month. Includes a dedicated support manager, audit logs, custom data retention, 1 TB storage, 99.95 percent uptime SLA.
Contoso gives a 10 percent annual-billing discount on Team and Enterprise only; Basic has no annual discount. Contoso offers a 30-day free trial on the Team plan. Enterprise requires a minimum of 25 users.

3. Worked example
A team of 20 people needs SSO. Northwind Scale costs 99 USD per user per month, which is 1980 USD per month, or 1683 USD per month with the 15 percent annual discount. Contoso Team costs 49 USD per user per month, which is 980 USD per month, or 882 USD per month with the 10 percent annual discount. For this team Contoso Team is cheaper.

4. Security and compliance
Northwind reports SOC 2 Type II and ISO 27001. Contoso reports SOC 2 Type II only. Neither vendor offers on-premises deployment. Northwind hosts data in the US and EU; Contoso hosts in the US only.

5. Not covered
This document does not state either vendor's customer count, founding year, headquarters, mobile app availability or API rate limits.
`

export const DEMO_QUESTIONS = [
  { label: 'Grounded: compare pricing', text: 'Compare Northwind Analytics and Contoso Insights pricing.' },
  { label: 'Grounded: 20 people, SSO, annual', text: 'Which is cheaper for a 20-person team that needs SSO with annual billing, and by how much?' },
  { label: 'Out of scope (should say "not in the document")', text: 'How many customers does Northwind Analytics have?' },
]