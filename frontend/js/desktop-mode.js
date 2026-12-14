/**
 * SnapClass Desktop-Mode Viewport Helper
 * Ensures phones render SnapClass in crisp 1280px desktop layout mode
 * fitted to screen width while preserving pinch-to-zoom and zero backend impact.
 */
(function () {
  'use strict';

  var DESKTOP_WIDTH = 1280;

  function isSmallTouchDevice() {
    var sw = window.screen && window.screen.width ? window.screen.width : window.innerWidth;
    var hasTouch = ('ontouchstart' in window) || (navigator.maxTouchPoints && navigator.maxTouchPoints > 0);
    return Boolean(hasTouch && sw > 0 && sw < 1024);
  }

  function applyDesktopViewport() {
    var meta = document.querySelector('meta[name="viewport"]');
    if (!meta) {
      meta = document.createElement('meta');
      meta.name = 'viewport';
      document.head.appendChild(meta);
    }

    if (isSmallTouchDevice()) {
      document.documentElement.classList.add('desktop-mode-phone');
      var screenW = Math.min(
        window.screen && window.screen.width ? window.screen.width : DESKTOP_WIDTH,
        window.screen && window.screen.availWidth ? window.screen.availWidth : DESKTOP_WIDTH
      );
      var fitScale = Math.max(0.25, Math.min(1, +(screenW / DESKTOP_WIDTH).toFixed(4)));
      meta.setAttribute(
        'content',
        'width=' + DESKTOP_WIDTH +
        ', initial-scale=' + fitScale +
        ', minimum-scale=' + Math.min(fitScale, 0.25) +
        ', maximum-scale=5.0, user-scalable=yes'
      );
    } else {
      document.documentElement.classList.remove('desktop-mode-phone');
      meta.setAttribute(
        'content',
        'width=' + DESKTOP_WIDTH + ', initial-scale=1.0, maximum-scale=5.0, user-scalable=yes'
      );
    }
  }

  applyDesktopViewport();
  window.addEventListener('orientationchange', function () {
    setTimeout(applyDesktopViewport, 120);
  });
})();
