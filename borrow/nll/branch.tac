proc @main:
  %0 = const 1;
  %2 = addr %1, 1;
  store %2, %0;
  %3 = const 0;
  %6 = addr %1, 0;
  %7 = load %6;
  %8 = const 0;
  %9 = sub %7, %8;
  jl %9, %.L4;
  jmp %.L5;
%.L4:
  %3 = const 1;
%.L5:
  %10 = copy %3;
  %11 = addr %1, 1;
  %12 = copy %11;
  jz %10, %.L14;
  jmp %.L13;
%.L13:
  %16 = const 0;
  param 1, %16;
  call @__bx_print_int, 1;
  jmp %.L15;
%.L14:
  %17 = const 5;
  store %12, %17;
%.L15:
  %18 = addr %1, 0;
  %19 = load %18;
  param 1, %19;
  call @__bx_print_int, 1;
  ret;

