WITH c(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM c WHERE i<65535)
    SELECT writefile('test.zip', zipfile('f'||i, 'x'))>0 FROM c;
CREATE VIRTUAL TABLE temp.zz USING zipfile('test.zip');
INSERT INTO zz(name, data) VALUES('g', 'y');
SELECT count(*) FROM zipfile(readfile('test.zip'));
