int sum(int a, int b);

volatile int c;
void main()
{
    c = sum(1, 2);
}

int sum(int a, int b)
{
  return a+b;
}