SELECT ceil(99.9), ceiling(-99.01), floor(17), floor(-17.99);
SELECT quote(ceil(NULL)), ceil('-99.99');
SELECT round(ln(5),2), log(100.0), log(100), log(2,'256');
SELECT ln(-5), log(-5,100.0);
SELECT log(2,8), log(2,'8'), log(2,'8xyz'), log(2,x'38'),
         log(0.5,8), log(0.0,8.0), log(1.0,8.0);
