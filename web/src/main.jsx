import React from "react";
import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/style.css";
import "./styles.css";
import App from "./App";

const root = document.getElementById("runtime-flow-root");
if (root) {
  createRoot(root).render(<App />);
}
