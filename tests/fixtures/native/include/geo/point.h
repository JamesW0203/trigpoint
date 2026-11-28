/** Points and shapes. */
#pragma once

#if defined(_WIN32)
#define GEO_API __declspec(dllexport)
#else
#define GEO_API __attribute__((visibility("default")))
#endif

namespace geo {

struct Point {
  double x, y;
  double norm() const;
};

GEO_API double dist(const Point& a, const Point& b);

class GEO_API Shape {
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

struct Square : Shape {
  double side = 1;
  double area() const override { return side * side; }
};

Circle make_circle(double r);

}  // namespace geo
