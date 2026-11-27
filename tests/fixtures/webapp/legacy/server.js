const db = require("./db");
const { format } = require("../src/utils");
const express = require("express");

function handler(req, res) {
  res.send(format(db.query("select 1").length));
}

module.exports = { handler };
