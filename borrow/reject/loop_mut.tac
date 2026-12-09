proc @main:
  %0 = const 0;
  %2 = addr %1, 1;
  store %2, %0;
  %3 = addr %1, 1;
  %4 = copy %3;
  %5 = const 0;
  %6 = copy %5;
%.L7:
  %10 = const 3;
  %11 = sub %6, %10;
  jl %11, %.L8;
  jmp %.L9;
%.L8:
  %13 = load %4;
  %14 = const 1;
  %12 = add %13, %14;
  store %4, %12;
  %15 = addr %1, 0;
  %16 = load %15;
  param 1, %16;
  call @__bx_print_int, 1;
  %18 = const 1;
  %17 = add %6, %18;
  %6 = copy %17;
  jmp %.L7;
%.L9:
  ret;

