# The hosted copy

Runs on Harbor, project `tally`. A push to `main` deploys it. Without a domain of its own it answers on tally.harbor.example.

## Our domain

`totals.example.org` is registered at Gandy (the owner's account). To point it at Harbor: Gandy → Domains → example.org →
DNS records → Add: type `CNAME`, name `totals`, value `edge.harbor.example.`, TTL 300. Harbor notices within ten minutes and
gets the certificate by itself. Not done yet.
