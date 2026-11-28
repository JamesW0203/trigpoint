#include <geo/point.h>
#include <vector>

static int helper() { return 1; }

int main() {
  geo::Point p{1, 2};
  p.norm();
  geo::dist(p, p);
  std::vector<int> v;
  v.size();
  auto* c = new geo::Circle(2.0);
  c->area();
  auto made = geo::make_circle(1.0);
  made.area();  // the type comes from a return value: only the compiler knows
  return helper();
}
