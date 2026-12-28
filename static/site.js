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

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)");

if (!reducedMotion.matches && finePointer.matches) {
  const glow = document.createElement("div");
  glow.className = "pointer-glow";
  glow.setAttribute("aria-hidden", "true");
  document.body.append(glow);

  let pointerFrame = 0;
  document.addEventListener("pointermove", event => {
    if (pointerFrame) return;
    pointerFrame = window.requestAnimationFrame(() => {
      document.documentElement.style.setProperty("--pointer-x", `${event.clientX}px`);
      document.documentElement.style.setProperty("--pointer-y", `${event.clientY}px`);
      pointerFrame = 0;
    });
  }, { passive: true });

  document.addEventListener("pointerleave", () => {
    glow.style.opacity = "0";
  });
  document.addEventListener("pointerenter", () => {
    glow.style.opacity = "";
  });
}

if (!reducedMotion.matches && "IntersectionObserver" in window) {
  const revealTargets = document.querySelectorAll(
    ".home-card, .info-card, .plan, .step, .scan-card, .closing-card"
  );
  const revealObserver = new IntersectionObserver((entries, observer) => {
    entries.forEach(entry => {
      if (entry.isIntersecting) {
        entry.target.classList.add("is-visible");
        observer.unobserve(entry.target);
      }
    });
  }, { threshold: 0.12 });

  revealTargets.forEach(target => {
    target.classList.add("reveal");
    revealObserver.observe(target);
  });
}
