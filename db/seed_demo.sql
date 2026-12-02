-- Demo data for development and the contract tests. Mirrors agent/crm/memory.py and agent/ai/sources.py MemorySources.
-- Never run this against a production database.
INSERT INTO customers (id, name, phone, email, tier, since) VALUES
  ('C-1001', 'Rahim Uddin',  '+8801711000101', 'rahim@example.com',  'Premium', '2023-04-01'),
  ('C-1002', 'Nusrat Jahan', '+8801811000214', 'nusrat@example.com', NULL,      '2024-01-01'),
  ('C-1003', 'Tasnim Akter', '+8801911000077', 'tasnim@example.com', NULL,      '2025-02-01')
ON CONFLICT DO NOTHING;

INSERT INTO orders (ref, customer_id, status, eta) VALUES ('50218', 'C-1001', 'Shipped', 'Arrives tomorrow by 13:00')
ON CONFLICT DO NOTHING;

INSERT INTO cases (id, number, customer_id, subject, status) VALUES ('K-1', '00003341', 'C-1001', 'Delivery address change', 'Open')
ON CONFLICT DO NOTHING;
SELECT setval('case_seq', 1, true);

INSERT INTO slots (id, service, start_at, end_at) VALUES
  ('S-1', 'consultation', '2026-11-29 10:00', '2026-11-29 10:30'),
  ('S-2', 'consultation', '2026-11-29 11:30', '2026-11-29 12:00')
ON CONFLICT DO NOTHING;

INSERT INTO calls (call_id, started_at, duration_s, caller_phone, customer_id, language, outcome, summary, intent, sentiment, p50_s) VALUES
  ('1042', '2026-11-28 14:21+06', 94,  '+8801711000101', 'C-1001', 'bn',  'Handoff',   'Asked for order status, then for a person.',                        'Order or case status', 0.2,   0.97),
  ('1041', '2026-11-28 14:18+06', 121, '+8801811000214', 'C-1002', 'en',  'Resolved',  'Booked a consultation for Sunday 10:00.',                           'Book appointment',     0.6,   0.91),
  ('1040', '2026-11-28 14:12+06', 203, '+8801911000077', 'C-1003', 'bn',  'Handoff',   'Late delivery complaint. Caller became upset; handoff came late.',  'Complaint',            -0.78, 1.12),
  ('1038', '2026-11-28 13:57+06', 18,  '+8801511000902', NULL,     'mix', 'Abandoned', 'Hung up during the greeting.',                                      'Product and policy',   -0.1,  NULL)
ON CONFLICT DO NOTHING;

INSERT INTO kb_articles (id, title, status, valid_to, spoken_en, body) VALUES
  ('KB-01', 'Opening hours and holidays', 'Published', NULL, '', ''),
  ('KB-02', 'Return and refund policy',   'Published', NULL, 'Items can be returned within seven days of delivery.', ''),
  ('KB-06', 'Eid holiday schedule',       'Expired',   '2026-06-30', '', ''),
  ('KB-07', 'Warranty terms',             'Draft',     NULL, '', 'Six month limited warranty; see terms.')
ON CONFLICT DO NOTHING;

INSERT INTO live_calls (id, name, intent, sentiment, human) VALUES
  ('L5', 'Tasnim Akter', 'Complaint', -0.78, false),
  ('L2', 'Farhan Ahmed', 'Book appointment', 0.4, false)
ON CONFLICT DO NOTHING;

INSERT INTO unanswered_questions (question)
SELECT q FROM (
  SELECT 'Do you deliver on Friday?' AS q, generate_series(1, 9)
  UNION ALL SELECT 'Can I change my delivery time slot?', generate_series(1, 7)
  UNION ALL SELECT 'Do you charge for rescheduling?', generate_series(1, 4)
) s
WHERE NOT EXISTS (SELECT 1 FROM unanswered_questions);
