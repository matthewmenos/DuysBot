const menuButton = document.querySelector(".nav-toggle");
const navigation = document.querySelector("#site-nav");

function closeNavigation() {
  menuButton.setAttribute("aria-expanded", "false");
  menuButton.setAttribute("aria-label", "Open navigation");
  navigation.classList.remove("is-open");
}

menuButton.addEventListener("click", () => {
  const isOpen = menuButton.getAttribute("aria-expanded") === "true";
  menuButton.setAttribute("aria-expanded", String(!isOpen));
  menuButton.setAttribute("aria-label", isOpen ? "Open navigation" : "Close navigation");
  navigation.classList.toggle("is-open", !isOpen);
});

navigation.addEventListener("click", event => {
  if (event.target.closest("a")) closeNavigation();
});

document.addEventListener("keydown", event => {
  if (event.key === "Escape") closeNavigation();
});
