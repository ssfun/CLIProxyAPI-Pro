import { plugin } from 'bun';

// Without Vite, Bun imports SCSS as a path. In markup tests styles.search
// would then pass String.prototype.search to React instead of a class name.
plugin({
  name: 'scss-modules',
  setup(build) {
    build.onLoad({ filter: /\.module\.scss$/ }, () => ({
      contents: 'export default Object.create(null);',
      loader: 'js',
    }));
  },
});
