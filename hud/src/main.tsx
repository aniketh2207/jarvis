import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import FullScreen from "./FullScreen";
import "./styles.css";

// lib.rs opens the full-screen window at index.html?full
const isFullScreen = new URLSearchParams(window.location.search).has("full");

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>{isFullScreen ? <FullScreen /> : <App />}</React.StrictMode>
);
