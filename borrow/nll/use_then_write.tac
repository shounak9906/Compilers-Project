proc @main:
  %0 = const 1;
  %2 = addr %1, 1;
  store %2, %0;
  %3 = addr %1, 0;
  %4 = copy %3;
  %5 = load %4;
  param 1, %5;
  call @__bx_print_int, 1;
  %6 = const 2;
  %7 = addr %1, 1;
  store %7, %6;
  %8 = addr %1, 0;
  %9 = load %8;
  param 1, %9;
  call @__bx_print_int, 1;
  ret;

