-- Apply to the isolated fixture after migrations 001–008 and fixture.sql, before 009.
UPDATE clients SET phone='8 (202) 555-0182' WHERE id=202;
UPDATE v7_max_memberships SET phone='7 202 555-0182',contact_name='Existing employee' WHERE id=3;
UPDATE clients SET phone='+7 (202) 555-0183',first_free_used=1 WHERE id=101;
INSERT INTO cases(client_id,title,crop,creation_key,is_free)
  VALUES (101,'Historical fixture','Wheat',REPEAT('a',64),1);
UPDATE payments SET used_cases=1 WHERE client_id=101;
