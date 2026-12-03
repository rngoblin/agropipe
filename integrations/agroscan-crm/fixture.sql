-- Disposable contract test only, against a fresh empty v7_test database.
INSERT INTO clients(id,name) VALUES
  (101,'Synthetic A'), (202,'Synthetic B'), (303,'Synthetic expired'), (404,'Synthetic blocked');
INSERT INTO v7_max_access VALUES (101,1), (202,1), (303,1), (404,0);
INSERT INTO v7_max_memberships(id,client_id,bot,max_user,active) VALUES
  (1,101,'90001','10001',1), (2,101,'90001','10002',1), (3,202,'90001','20002',1),
  (4,303,'90001','30003',1), (5,404,'90001','40004',1), (6,101,'90001','50005',0);
INSERT INTO payments(client_id,plan_code,amount,case_limit,duration_months,status,paid_at,expires_at) VALUES
  (101,'MONTH',1,2,1,'PAID',UTC_TIMESTAMP(),DATE_ADD(UTC_TIMESTAMP(), INTERVAL 1 DAY)),
  (303,'MONTH',1,2,1,'PAID',DATE_SUB(UTC_TIMESTAMP(), INTERVAL 2 DAY),DATE_SUB(UTC_TIMESTAMP(), INTERVAL 1 DAY));
