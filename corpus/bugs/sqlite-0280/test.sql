SELECT ieee754(1,1024), ieee754(4503599627370495,972);
SELECT ieee754(-1,1024), ieee754(-4503599627370495,972);
SELECT ieee754(4503599627370495,973) is null;
SELECT ieee754(0.0), hex(ieee754_to_blob(ieee754(0,-1075)));
SELECT ieee754(-0.0), hex(ieee754_to_blob(ieee754(-1,-3071)));
SELECT ieee754(0,999), ieee754(0,1000), ieee754(0,-1000), ieee754(0,-1074),
         ieee754(0,10000), ieee754(0,-10000);
