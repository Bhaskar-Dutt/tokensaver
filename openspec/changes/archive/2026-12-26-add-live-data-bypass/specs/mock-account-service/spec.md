# Spec Delta: mock-account-service

## Purpose

A stand-in for the account system that answers live queries in tests and demos: fake customers with orders,
refunds and invoices, generated from a seed so every run sees the same records, and holding no real customer data.

## ADDED Requirements

### Requirement: Seeded fake accounts
The mock account service SHALL generate its customers, orders, refunds and invoices from a seed, so the same seed
and size MUST give identical records. Every name MUST come from a fixed list of made-up names, every email MUST end
in `@example.com`, and records MUST NOT hold real customer data.

#### Scenario: Mock service returns seeded data deterministically
- **GIVEN** two mock services built with seed 7 and one built with seed 8, all with 50 customers
- **WHEN** each lists the orders, refunds and invoices of customer `C-0001`
- **THEN** the two seed-7 services return identical records
- **AND** the seed-8 service returns different records

#### Scenario: Seeded data holds no real customer data
- **GIVEN** a mock service built with any seed
- **WHEN** all its customers are listed
- **THEN** every email ends in `@example.com` and every name is one of the service's made-up names

### Requirement: Account lookups
The service SHALL return one customer's orders, refunds and invoices, and one order by its id. Every refund and
invoice MUST belong to an order of the same customer. An unknown customer or order id MUST return a not-found
result, not an error.

#### Scenario: Records belong to their customer
- **GIVEN** a mock service built with seed 7
- **WHEN** the refunds and invoices of each customer are listed
- **THEN** each refers to an order of that same customer

#### Scenario: An unknown id is not found
- **GIVEN** a mock service with customers `C-0001` to `C-0050`
- **WHEN** customer `C-9999` and order `O-999999` are looked up
- **THEN** both lookups report not found
