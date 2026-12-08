
// Scripts
(function ($) {
    "use strict";

    // Year
    const yearElement = document.getElementById('year');

    if (yearElement) {
        yearElement.textContent = new Date().getFullYear();
    }


        // Section Comesup
            document.querySelectorAll('a[href^="#"]').forEach(function (link) {
                link.addEventListener('click', function (e) {

                    const id = this.getAttribute('href');
                    if (!id || id === '#') return;

                    const target = document.querySelector(id);

                    if (!target) return;
                    e.preventDefault();

                    const nav = document.getElementById('mainNav');
                    const offset = nav ? nav.offsetHeight : 0;

                    const top = target.getBoundingClientRect().top +
                    window.pageYOffset - offset;

                    // Smooth scroll without adding hash to URL
                    window.scrollTo({
                        top: top,
                        behavior: 'smooth'
                    });

                    // Remove any existing hash from URL
                    history.replaceState(
                        null,
                        '',
                        window.location.pathname +
                        window.location.search
                    );
                });
            });


    // Floating WhatsApp
    document.addEventListener('DOMContentLoaded', function () {

        const socialMediaSection = document.querySelector('.social-media-section');

        if (socialMediaSection) {
            setTimeout(function () {
                socialMediaSection.style.display = 'block';
            }, 5000);
        }

        // Close mobile navigation after clicking a link
        document.querySelectorAll('#mainNav .navbar-nav .nav-link').forEach(function (link) {

            link.addEventListener('click', function () {

                const navCollapse = document.getElementById('navbars');

                if (
                    navCollapse &&
                    navCollapse.classList.contains('show') &&
                    window.bootstrap
                ) {
                    bootstrap.Collapse.getOrCreateInstance(navCollapse).hide();
                }

            });

        });

    });

    // Passive event listeners
    jQuery.event.special.touchstart = {
        setup: function (_, ns, handle) {
            this.addEventListener("touchstart", handle, {
                passive: !ns.includes("noPreventDefault")
            });
        }
    };

    jQuery.event.special.touchmove = {
        setup: function (_, ns, handle) {
            this.addEventListener("touchmove", handle, {
                passive: !ns.includes("noPreventDefault")
            });
        }
    };

    jQuery.event.special.wheel = {
        setup: function (_, ns, handle) {
            this.addEventListener("wheel", handle, {
                passive: true
            });
        }
    };

    jQuery.event.special.mousewheel = {
        setup: function (_, ns, handle) {
            this.addEventListener("mousewheel", handle, {
                passive: true
            });
        }
    };

})(window.jQuery);

// End Script