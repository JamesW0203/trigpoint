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
  return helper();
}
