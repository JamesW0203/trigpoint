const fs = require("fs");
const { slugify } = require("./util");

function run() {
  fs.writeFileSync("out.txt", slugify("Hello"));
}

module.exports = {
  run,
  helper: function () {
    return run();
  },
};
