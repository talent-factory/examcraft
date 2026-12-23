const path = require('path');
const fs = require('fs');

module.exports = {
  typescript: {
    enableTypeChecking: false, // Disable TypeScript type checking in webpack
  },
  style: {
    postcss: {
      mode: 'extends',
      loaderOptions: (postcssLoaderOptions) => {
        postcssLoaderOptions.postcssOptions.plugins = [
          [
            'tailwindcss',
            {
              config: './tailwind.config.js',
            },
          ],
          'autoprefixer',
        ];
        return postcssLoaderOptions;
      },
    },
  },
  webpack: {
    configure: (webpackConfig) => {
      // Remove ModuleScopePlugin to allow imports from workspace packages
      webpackConfig.resolve.plugins = webpackConfig.resolve.plugins.filter(
        plugin => plugin.constructor.name !== 'ModuleScopePlugin'
      );

      // Disable symlinks to prevent TypeScript from following them
      webpackConfig.resolve.symlinks = false;

      // Add workspace packages to module resolution
      // NOTE: @examcraft/core points to lib (library entry), not src/ directory
      // This prevents conflicts with index.tsx (React app entry point)
      // Docker: Premium/Enterprise mounted at /premium and /enterprise (see docker-compose.full.yml)
      // Render.com: Use relative paths from monorepo root
      const isProd = process.env.NODE_ENV === 'production';
      const emptyModulePath = path.resolve(__dirname, 'src/utils/emptyModule.ts');

      const premiumCandidate = isProd
        ? path.resolve(__dirname, '../../premium/frontend/src')
        : path.resolve('/premium/frontend/src');
      const enterpriseCandidate = isProd
        ? path.resolve(__dirname, '../../enterprise/frontend/src')
        : path.resolve('/enterprise/frontend/src');

      const premiumPath = fs.existsSync(premiumCandidate) ? premiumCandidate : emptyModulePath;
      const enterprisePath = fs.existsSync(enterpriseCandidate) ? enterpriseCandidate : emptyModulePath;

      webpackConfig.resolve.alias = {
        ...webpackConfig.resolve.alias,
        '@examcraft/core': path.resolve(__dirname, 'src/lib'),
        '@examcraft/premium': premiumPath,
        '@examcraft/enterprise': enterprisePath,
        // react-router 7 has no "production" condition in its "exports" field, so
        // webpack would bundle the development build. Alias both entry points:
        // a mix of the two builds would create separate React contexts.
        ...(isProd && {
          'react-router$': path.resolve(__dirname, 'node_modules/react-router/dist/production/index.mjs'),
          'react-router/dom$': path.resolve(__dirname, 'node_modules/react-router/dist/production/dom-export.mjs'),
        }),
      };

      // Configure module resolution to prefer .tsx over .ts for entry points
      // This ensures CRA uses index.tsx (React app) instead of index.ts (library exports)
      webpackConfig.resolve.extensions = [
        '.tsx', '.ts', '.jsx', '.js', '.json', '.wasm', '.mjs'
      ];

      // Include workspace packages in Babel compilation (but not TypeScript checking)
      const oneOfRule = webpackConfig.module.rules.find(rule => rule.oneOf);
      if (oneOfRule) {
        const tsRule = oneOfRule.oneOf.find(
          rule => rule.test && rule.test.toString().includes('tsx')
        );
        if (tsRule) {
          // Extend include to cover workspace packages for Babel transpilation
          // Docker: Premium/Enterprise mounted at /premium and /enterprise
          // Render.com: Use relative paths from monorepo root
          tsRule.include = [
            tsRule.include,
            premiumPath,
            enterprisePath,
          ].filter(Boolean);

          // Disable TypeScript checking for workspace packages
          // TypeScript will only check Core files, Webpack will transpile Premium/Enterprise
          if (tsRule.options && tsRule.options.compilerOptions) {
            tsRule.options.compilerOptions.skipLibCheck = true;
          }
        }
      }

      // Disable TypeScript type checking plugin completely
      // Premium/Enterprise packages have their own tsconfig.json and will be checked separately
      webpackConfig.plugins = webpackConfig.plugins.filter(
        plugin => plugin.constructor.name !== 'ForkTsCheckerWebpackPlugin'
      );

      // Exclude test files and setup files from production build
      webpackConfig.module.rules.push({
        test: /\.(test|spec)\.(ts|tsx|js|jsx)$|setupTests\.(ts|tsx|js|jsx)$/,
        loader: 'ignore-loader',
      });

      return webpackConfig;
    },
  },
  jest: {
    configure: {
      transformIgnorePatterns: [
        'node_modules/(?!(axios)/)',
      ],
      moduleNameMapper: {
        '^react-markdown$': '<rootDir>/src/__mocks__/react-markdown.js',
        '^remark-gfm$': '<rootDir>/src/__mocks__/remark-gfm.js',
        '^react-syntax-highlighter(.*)$': '<rootDir>/src/__mocks__/react-syntax-highlighter.js',
        // react-router-dom 7 requires the subpath `react-router/dom`, which exists
        // only in the package's "exports" field; Jest 27 does not read that field.
        '^react-router/dom$': '<rootDir>/node_modules/react-router/dist/development/dom-export.js',
      },
    },
  },
}
