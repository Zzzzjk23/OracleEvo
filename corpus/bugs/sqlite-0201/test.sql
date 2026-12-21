SELECT decimal(1);
SELECT decimal('+0'), decimal('-0');
SELECT decimal('1.0');
SELECT decimal('0001.0');
SELECT decimal('+0001.0');
SELECT decimal('-0001.0');
SELECT decimal('-0000.0');
SELECT decimal(0.0)==decimal(-0.0);
