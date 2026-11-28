/** Points and shapes. */
#pragma once

namespace geo {

struct Point {
  double x, y;
  double norm() const;
};

double dist(const Point& a, const Point& b);

class Shape {
 public:
  virtual double area() const = 0;
  virtual ~Shape() = default;
};

class Circle : public Shape {
 public:
  explicit Circle(double r) : r_(r) {}
  double area() const override;
  /** Scaled copy, defined inline. */
  Circle scaled(double k) const { return Circle(r_ * k); }
  double grow(double k) { return scaled(k).area() + bump(); }

 private:
  double bump() { return center_.norm(); }
  Point center_{0, 0};
  double r_;
};

}  // namespace geo
