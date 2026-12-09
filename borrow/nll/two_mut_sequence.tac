proc @bump(%p):
  %1 = load %p;
  %2 = const 1;
  %0 = add %1, %2;
  store %p, %0;
  ret;

proc @main:
  %0 = const 1;
  %2 = addr %1, 1;
  store %2, %0;
  %3 = addr %1, 1;
  %4 = copy %3;
  param 1, %4;
  call @bump, 1;
  %5 = addr %1, 1;
  %6 = copy %5;
  param 1, %6;
  call @bump, 1;
  %7 = addr %1, 0;
  %8 = load %7;
  param 1, %8;
  call @__bx_print_int, 1;
  ret;

