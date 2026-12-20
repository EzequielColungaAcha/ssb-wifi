/**
 * SSB WiFi Kiosk - User Configuration
 *
 * Edit this file to customize the kiosk display content.
 * Changes take effect on page reload.
 *
 * Each quadrant can be customized independently:
 * - quadrant1: Top-left (brand/logo)
 * - quadrant2: Top-right (rotating fries)
 * - quadrant3: Bottom-left (rotating burgers)
 * - quadrant4: Bottom-right (rotating drinks beside the QR)
 */

const KIOSK_CONFIG = {
  // Quadrant 1: Brand/Logo area (top-left)
  quadrant1: {
    title: 'Super Smash Burger',
    subtitle: 'Las mejores hamburguesas de la ciudad',
    // Optional: custom background color/gradient
    // backgroundColor: "linear-gradient(145deg, #ff6b00 0%, #ff8c00 100%)"
  },

  // Quadrant 2: Rotating fries (top-right)
  quadrant2: {
    rotateIntervalMs: 8000,
    fries: [
      {
        name: 'Papas Fritas',
        image: '/static/assets/Papas.png',
      },
      {
        name: 'Papas Fritas con Cheddar y Bacon',
        image: '/static/assets/Papas-CheddyBacon.png',
      },
    ],
    // Optional: custom background
    // backgroundColor: "#000000"
  },

  // Quadrant 3: Rotating burgers (bottom-left)
  quadrant3: {
    rotateIntervalMs: 8000,
    burgers: [
      {
        name: 'Americana',
        image: '/static/assets/Americana.png',
        description:
          'Pan de papa con doble carne smash, cada carne lleva 2 fetas de queso cheddar, tomate, lechuga y salsa thousand island.',
      },
      {
        name: 'Bacon Jam',
        image: '/static/assets/Bacon-Jam.png',
        description:
          'Pan de papa con doble carne smash, cada carne lleva 2 fetas de queso cheddar, bacon jam (reducción de panceta, cebolla, miel, azúcar, café) y salsa thousand island.',
      },
      {
        name: 'Clásica',
        image: '/static/assets/Clasica.png',
        description:
          'Pan de papa con doble carne smash, cada carne lleva 2 fetas de queso cheddar.',
      },
      {
        name: 'Oklahoma',
        image: '/static/assets/Oklahoma.png',
        description:
          'Pan de papa con doble carne smash, cada carne lleva 2 fetas de queso cheddar, cebolla grillada que se hace a la plancha junto con la carne.',
      },
      {
        name: 'Palta',
        image: '/static/assets/Palta.png',
        description:
          'Pan de papa con doble carne smash, cada carne lleva 2 fetas de queso cheddar, palta (palta con ajo y albahaca) y un huevo.',
      },
    ],
    // Optional: custom background
    // backgroundColor: "#000000"
  },

  // Quadrant 4: Rotating drinks beside the QR (bottom-right)
  quadrant4: {
    rotateIntervalMs: 8000,
    drinks: [
      { name: 'Agua', image: '/static/assets/agua.png', tightCrop: true },
      { name: 'Coca-Cola', image: '/static/assets/coca.png' },
      { name: 'Fanta', image: '/static/assets/fanta.png' },
      { name: 'Sprite', image: '/static/assets/sprite.png' },
    ],
  },

  // Optional: Custom CSS to inject
  // customCSS: `
  //     .quadrant-1 { font-family: 'Comic Sans MS', cursive; }
  // `
};

/**
 * ADVANCED CUSTOMIZATION
 *
 * To use custom images:
 * 1. Place your images in /opt/ssb-wifi-kiosk/web/static/assets/
 * 2. Reference them in your HTML or CSS as /static/assets/your-image.png
 *
 * To add a custom logo:
 * 1. Save your logo as /opt/ssb-wifi-kiosk/web/static/assets/logo.png
 * 2. The template will automatically display it in quadrant 1
 *
 * For more advanced customization:
 * Edit /opt/ssb-wifi-kiosk/web/templates/index.html directly
 */
