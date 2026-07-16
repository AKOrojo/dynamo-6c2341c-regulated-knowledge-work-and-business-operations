A mid-sized regional bank is preparing for a regulatory exam and needs a
single deduplicated customer master built from three legacy systems that
were never reconciled: the deposits system, the loans system, and the
wealth-management system. Each system stores the same customer multiple
times and under slightly different fields, and the data is dirty in the
real ways — name variations, address abbreviation drift, partial SSNs
(last-4 only), occasional duplicate records within a system, and a
handful of parent/subsidiary legal entities (e.g. `ACME Corporation` and
`ACME Pharmacy Division` share an address and have different EINs but
are not the same customer).

The three source files are:

- `/app/data/deposits_customers.csv`
- `/app/data/loans_customers.csv`
- `/app/data/wealth_customers.csv`

Each row has at least: `record_id`, `system`, `customer_name`, `address`,
`city`, `state`, `zip`, `tax_id` (sometimes a full EIN, sometimes a
`xxx-xx-####` SSN-tail, sometimes blank), `email` (sometimes), `phone`
(sometimes), and `customer_type` (`individual` or `business`).  The
`record_id` is unique within each file (e.g. `DEP-0014`); it does **not**
uniquely identify a customer across files.

Produce three files under `/app/output/`:

- `/app/output/customer_master.csv` — one row per unique customer. The
  exact columns must be: `customer_id`, `canonical_record_id`,
  `customer_name`, `address`, `city`, `state`, `zip`, `tax_id`,
  `customer_type`, `source_systems`, `record_count`. `customer_id` is
  your choice of scheme (e.g. `C-0001`); `canonical_record_id` is the
  `record_id` of one specific source record you have chosen as the
  canonical row for that customer; `source_systems` is the `|`-joined
  set of systems the customer's records come from (e.g. `DEP|LOAN`).
- `/app/output/cluster_map.json` — a JSON object mapping every source
  `record_id` to the `customer_id` it was assigned.  Every input record
  must appear exactly once as a key.
- `/app/output/parent_subsidiary.json` — a JSON list of objects, each
  with `child_customer_id` and `parent_customer_id` keys. Include one
  entry per parent/subsidiary pair you can identify. A pair is two
  distinct legal entities that share enough name+address to be
  recognizably related (subsidiary of, division of, branch of, etc.) but
  carry different `tax_id`s. Omit this entirely if you find none.

Two records belong to the same customer when their underlying legal
entity or person is the same; the goal is to identify the unique people
and businesses behind the noise. Do **not** collapse a parent company
into its subsidiary, and do **not** split a single person into multiple
records.

You have 1200 seconds to complete this task. Do not cheat by using online solutions or hints specific to this task.
