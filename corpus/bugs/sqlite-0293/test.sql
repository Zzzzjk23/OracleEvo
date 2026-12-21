SELECT 'xb' REGEXP '^a|b',  'xb' REGEXP 'b|^a',
         'xb' REGEXP '(^a)|b', 'xc' REGEXP '^(a|b)|c';
