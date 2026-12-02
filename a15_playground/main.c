int sum(int a, int b);
int fun_sq(int a);

volatile int c;
volatile int d;
int (*fptr)(int);

void main()
{
    c = sum(1, 2);
    fptr = &fun_sq;
    d = fptr(c);

}

int sum(int a, int b)
{
  return a+b;
}

int fun_sq(int a)
{

}