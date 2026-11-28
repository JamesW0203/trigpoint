#include "geo/point.h"

#include <cmath>
#include <vector>

double geo::Point::norm() const { return std::sqrt(x * x + y * y); }

namespace geo {

double dist(const Point& a, const Point& b) {
  Point d{a.x - b.x, a.y - b.y};
  return d.norm();
}

double Circle::area() const { return 3.14159 * r_ * r_; }

Circle make_circle(double r) { return Circle(r); }

}  // namespace geo
