import { useEffect, useRef, useState } from "react";
import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

type Props = {
  phase: number;
  elapsed: number;
  measured: number;
  collected: number;
  reset: number;
  hold: boolean;
};

function buildRobot(scene: T.Scene) {
  const metal = new T.MeshPhysicalMaterial({
    color: 0xe3e9ef,
    metalness: 1,
    roughness: 0.17,
    clearcoat: 0.75,
    iridescence: 0.32,
    iridescenceIOR: 1.7,
  });
  const satin = new T.MeshStandardMaterial({ color: 0x9299a0, metalness: 0.88, roughness: 0.29 });
  const black = new T.MeshStandardMaterial({ color: 0x171b20, metalness: 0.75, roughness: 0.31 });
  const bright = new T.MeshStandardMaterial({
    color: 0xe1ff9c,
    emissive: 0x6d8a44,
    emissiveIntensity: 0.55,
    roughness: 0.34,
  });
  const glass = new T.MeshPhysicalMaterial({
    color: 0xb6d4e5,
    metalness: 0.15,
    roughness: 0.1,
    transparent: true,
    opacity: 0.24,
    side: T.DoubleSide,
    depthWrite: false,
    clearcoat: 1,
    iridescence: 0.65,
  });
  const fluid = new T.MeshPhysicalMaterial({
    color: 0x9baeb9,
    metalness: 0.25,
    roughness: 0.12,
    transparent: true,
    opacity: 0.69,
    clearcoat: 1,
  });
  const line = new T.MeshBasicMaterial({ color: 0x59616a, transparent: true, opacity: 0.57 });
  function mesh(g: T.BufferGeometry, m: T.Material, parent: T.Object3D, x = 0, y = 0, z = 0) {
    const o = new T.Mesh(g, m);
    o.position.set(x, y, z);
    parent.add(o);
    return o;
  }
  const cyl = (p: T.Object3D, r: number, h: number, m: T.Material, x = 0, y = 0, z = 0, top = r) =>
    mesh(new T.CylinderGeometry(top, r, h, 64), m, p, x, y, z);
  function ring(
    p: T.Object3D,
    r: number,
    width: number,
    m: T.Material,
    x: number,
    y: number,
    z: number,
    flat = false,
  ) {
    const o = mesh(new T.TorusGeometry(r, width, 12, 96), m, p, x, y, z);
    if (flat) o.rotation.x = Math.PI / 2;
    return o;
  }
  const platform = new T.Group();
  platform.position.set(0.24, -0.1, 0.1);
  scene.add(platform);
  const board = new T.Shape();
  const w = 2.63,
    h = 1.15,
    c = 0.21;
  board.moveTo(-w + c, -h);
  board.lineTo(w - c, -h);
  board.lineTo(w, -h + c);
  board.lineTo(w, h - c);
  board.lineTo(w - c, h);
  board.lineTo(-w + c, h);
  board.lineTo(-w, h - c);
  board.lineTo(-w, -h + c);
  board.closePath();
  const slab = mesh(
    new T.ExtrudeGeometry(board, {
      depth: 0.08,
      bevelEnabled: true,
      bevelSize: 0.026,
      bevelThickness: 0.027,
      bevelSegments: 3,
    }),
    black,
    platform,
  );
  slab.rotation.x = -Math.PI / 2;
  for (const x of [-2.41, 2.41])
    for (const z of [-0.92, 0.92]) cyl(platform, 0.066, 0.023, satin, x, 0.095, z);
  for (let i = 0; i < 27; i++) {
    mesh(
      new T.BoxGeometry(0.009, 0.003, i % 5 === 0 ? 0.092 : 0.046),
      line,
      platform,
      -2.06 + i * 0.158,
      0.113,
      1.03,
    );
  }
  const base = new T.Group();
  base.position.x = -1.45;
  scene.add(base);
  cyl(base, 0.6, 0.11, black, 0, 0.069);
  cyl(base, 0.55, 0.09, metal, 0, 0.15, 0, 0.51);
  cyl(base, 0.49, 0.09, satin, 0, 0.232);
  cyl(base, 0.455, 0.055, black, 0, 0.298);
  cyl(base, 0.414, 0.29, metal, 0, 0.46, 0, 0.343);
  ring(base, 0.46, 0.011, metal, 0, 0.303, 0, true);
  ring(base, 0.38, 0.014, satin, 0, 0.552, 0, true);
  mesh(new T.BoxGeometry(0.131, 0.023, 0.013), bright, base, 0, 0.287, 0.458);

  function joint(p: T.Object3D, radius: number, width: number) {
    const g = new T.Group();
    p.add(g);
    const disc = (r: number, length: number, m: T.Material, z = 0) => {
      const o = cyl(g, r, length, m, 0, 0, z);
      o.rotation.x = Math.PI / 2;
      return o;
    };
    disc(radius, width, satin);
    for (const side of [-1, 1]) {
      const z = (side * width) / 2;
      disc(radius * 0.95, 0.05, metal, z);
      disc(radius * 0.76, 0.035, black, z + side * 0.035);
      disc(radius * 0.66, 0.045, metal, z + side * 0.05);
      ring(g, radius * 0.84, 0.008, metal, 0, 0, z + side * 0.038);
      ring(g, radius * 0.57, 0.005, satin, 0, 0, z + side * 0.076);
      for (let i = 0; i < 8; i++) {
        const a = (i * Math.PI) / 4;
        const bolt = cyl(
          g,
          radius * 0.044,
          0.011,
          satin,
          Math.cos(a) * radius * 0.72,
          Math.sin(a) * radius * 0.72,
          z + side * 0.052,
        );
        bolt.rotation.x = Math.PI / 2;
      }
    }
    return g;
  }
  const swivel = new T.Group();
  swivel.position.x = -1.45;
  scene.add(swivel);
  const shoulder = new T.Vector3(0, 0.67, 0);
  joint(swivel, 0.335, 0.62).position.copy(shoulder);
  function link(len: number, r: number, depth: number) {
    const group = new T.Group();
    swivel.add(group);
    const shape = new T.Shape();
    shape.moveTo(-r, 0);
    shape.quadraticCurveTo(-r, -r, 0, -r);
    shape.quadraticCurveTo(r, -r, r, 0);
    shape.lineTo(r * 0.72, len);
    shape.quadraticCurveTo(r * 0.72, len + r * 0.61, 0, len + r * 0.61);
    shape.quadraticCurveTo(-r * 0.72, len + r * 0.61, -r * 0.72, len);
    shape.closePath();
    for (const side of [-1, 1]) {
      const shell = mesh(
        new T.ExtrudeGeometry(shape, {
          depth: 0.085,
          bevelSize: 0.055,
          bevelThickness: 0.048,
          bevelSegments: 5,
          curveSegments: 20,
        }),
        metal,
        group,
        0,
        0,
        side * depth - 0.04,
      );
      shell.scale.x = 1.03;
      mesh(
        new T.CapsuleGeometry(r * 0.31, len * 0.57, 8, 20),
        black,
        group,
        0,
        len * 0.515,
        side * (depth + 0.092),
      );
      mesh(
        new T.CapsuleGeometry(r * 0.088, len * 0.47, 6, 14),
        satin,
        group,
        0,
        len * 0.51,
        side * (depth + 0.105),
      );
    }
    mesh(new T.CapsuleGeometry(r * 0.57, len * 0.71, 8, 24), glass, group, 0, len * 0.51, 0);
    for (const x of [-r * 0.6, r * 0.6])
      mesh(new T.CapsuleGeometry(0.037, len * 0.79, 6, 20), satin, group, x, len * 0.51, 0);
    return group;
  }
  const a = 1.78,
    b = 1.96;
  const upper = link(a, 0.212, 0.235),
    lower = link(b, 0.153, 0.157);
  const elbow = joint(swivel, 0.254, 0.53),
    wrist = joint(swivel, 0.174, 0.34);
  const tool = new T.Group();
  swivel.add(tool);
  cyl(tool, 0.155, 0.21, metal, 0, -0.165);
  cyl(tool, 0.132, 0.082, black, 0, -0.278);
  ring(tool, 0.122, 0.013, bright, 0, -0.3, 0, true);
  cyl(tool, 0.086, 0.231, glass, 0, -0.438, 0, 0.1);
  cyl(tool, 0.047, 0.21, metal, 0, -0.43, 0, 0.065);
  cyl(tool, 0.01, 0.22, satin, 0, -0.641, 0, 0.028);
  const stream = cyl(tool, 0.013, 1, fluid);
  stream.visible = false;

  function vessel(x: number, z: number) {
    const g = new T.Group();
    scene.add(g);
    g.position.set(x, 0.033, z);
    cyl(g, 0.34, 0.031, black, 0, -0.002);
    ring(g, 0.32, 0.013, satin, 0, 0.016, 0, true);
    const profile = [
      [0, 0.025],
      [0.255, 0.025],
      [0.287, 0.046],
      [0.3, 0.095],
      [0.305, 0.604],
      [0.313, 0.63],
      [0.29, 0.635],
      [0.282, 0.606],
      [0.277, 0.1],
      [0.26, 0.063],
      [0, 0.063],
    ].map(([r, y]) => new T.Vector2(r, y));
    mesh(new T.LatheGeometry(profile, 72), glass, g);
    ring(g, 0.302, 0.013, metal, 0, 0.628, 0, true);
    ring(g, 0.29, 0.009, satin, 0, 0.094, 0, true);
    for (let i = 1; i <= 6; i++) {
      mesh(
        new T.BoxGeometry(i % 2 === 0 ? 0.075 : 0.042, 0.006, 0.004),
        satin,
        g,
        0.03,
        0.13 + i * 0.064,
        0.3,
      );
    }
    const fill = cyl(g, 0.275, 1, fluid);
    const meniscus = ring(g, 0.273, 0.007, satin, 0, 0, 0, true);
    return (height: number) => {
      fill.visible = meniscus.visible = height > 0.004;
      fill.scale.y = Math.max(0.001, height);
      fill.position.y = 0.066 + height / 2;
      meniscus.position.y = 0.066 + height;
    };
  }
  const source = vessel(0.88, 0.49),
    target = vessel(1.89, 0.51);
  const poses = [
    [1.4, 1.56, 0.27],
    [0.88, 1.56, 0.49],
    [0.88, 1.31, 0.49],
    [1.89, 1.54, 0.51],
    [1.89, 1.46, 0.51],
    [1.4, 1.56, 0.27],
  ];
  const home = [1.42, 1.66, 0.22];
  const localTarget = new T.Vector3(home[0], home[1], home[2]);
  const up = new T.Vector3(0, 1, 0);
  const mid = new T.Vector3(),
    end = new T.Vector3(),
    delta = new T.Vector3();
  return (props: Props, dt: number, reduced: boolean) => {
    const desired = poses[props.phase] ?? home;
    const blend = props.hold ? 0 : reduced ? 1 : 1 - Math.exp(-6 * dt);
    localTarget.x += (desired[0] - localTarget.x) * blend;
    localTarget.y += (desired[1] - localTarget.y) * blend;
    localTarget.z += (desired[2] - localTarget.z) * blend;
    const dx = localTarget.x + 1.45,
      dz = localTarget.z;
    swivel.rotation.y = -Math.atan2(dz, dx);
    const horizontal = Math.hypot(dx, dz),
      vertical = localTarget.y - shoulder.y;
    const distance = Math.min(Math.hypot(horizontal, vertical), a + b - 0.02);
    const angle =
      Math.atan2(vertical, horizontal) +
      Math.acos((a * a + distance * distance - b * b) / (2 * a * distance));
    mid.set(a * Math.cos(angle), shoulder.y + a * Math.sin(angle), 0);
    end.set(horizontal, localTarget.y, 0);
    upper.position.copy(shoulder);
    upper.quaternion.setFromUnitVectors(up, delta.subVectors(mid, shoulder).normalize());
    lower.position.copy(mid);
    lower.quaternion.setFromUnitVectors(up, delta.subVectors(end, mid).normalize());
    elbow.position.copy(mid);
    wrist.position.copy(end);
    tool.position.copy(end);
    source(0.46 - (0.38 * props.collected) / 50);
    target((0.42 * props.measured) / 50);
    const drop = Math.max(0.03, end.y - 0.76 - (0.1 + (0.42 * props.measured) / 50));
    stream.visible =
      !props.hold &&
      props.phase === 4 &&
      props.elapsed > 0.8 &&
      props.measured > 0 &&
      Math.abs(localTarget.x - desired[0]) < 0.065;
    stream.scale.y = drop;
    stream.position.y = -0.75 - drop / 2;
    return (
      !props.hold &&
      Math.abs(localTarget.x - desired[0]) +
        Math.abs(localTarget.y - desired[1]) +
        Math.abs(localTarget.z - desired[2]) >
        0.001
    );
  };
}

export default function RobotScene(props: Props) {
  const host = useRef<HTMLDivElement>(null);
  const update = useRef(props);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    update.current = props;
  }, [props]);
  useEffect(() => {
    const node = host.current;
    if (!node) return;
    let renderer: T.WebGLRenderer;
    try {
      renderer = new T.WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      setUnavailable(true);
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.75));
    renderer.setClearColor(0x0a0a0a, 0);
    renderer.toneMapping = T.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.23;
    node.appendChild(renderer.domElement);
    const scene = new T.Scene();
    const studio = new T.Scene();
    studio.background = new T.Color(0x121418);
    function panel(
      x: number,
      y: number,
      z: number,
      w: number,
      h: number,
      color: number,
      power: number,
    ) {
      const m = new T.MeshBasicMaterial({
        color: new T.Color(color).multiplyScalar(power),
        side: T.DoubleSide,
        toneMapped: false,
      });
      const p = new T.Mesh(new T.PlaneGeometry(w, h), m);
      p.position.set(x, y, z);
      p.lookAt(0, 1.35, 0);
      studio.add(p);
    }
    panel(-3, 4, 4, 3.8, 1.5, 0xf5f2e9, 4);
    panel(4, 2, 2, 0.9, 5, 0xdce8ff, 4);
    panel(0, 5, -1, 6, 2.5, 0xfafaff, 3);
    panel(-4, 1.75, -3, 1.2, 4, 0xe7e1ff, 2.8);
    panel(1, 1, -4, 4, 0.55, 0xe1eaff, 3);
    panel(0, -2, 3, 5, 1.4, 0x929caa, 1.5);
    const pmrem = new T.PMREMGenerator(renderer);
    const env = pmrem.fromScene(studio, 0.024);
    scene.environment = env.texture;
    const key = new T.DirectionalLight(0xe5edff, 2.2);
    key.position.set(-3, 6, 4);
    scene.add(key);
    const rim = new T.DirectionalLight(0xffffff, 2.3);
    rim.position.set(3, 3, -4);
    scene.add(rim);
    scene.add(new T.HemisphereLight(0xdde7ff, 0x40434b, 1));
    const articulate = buildRobot(scene);
    const camera = new T.OrthographicCamera(-4, 4, 2.5, -2.5, 0.1, 70);
    const controls = new OrbitControls(camera, renderer.domElement);
    const reset = () => {
      camera.position.set(2.94, 3.97, 9.4);
      camera.zoom = 1;
      controls.target.set(-0.27, 1.32, 0);
      camera.updateProjectionMatrix();
      controls.update();
    };
    reset();
    controls.enablePan = false;
    controls.minZoom = 0.7;
    controls.maxZoom = 2.15;
    controls.minPolarAngle = 0.3;
    controls.maxPolarAngle = 1.52;
    controls.rotateSpeed = 0.66;
    let dirty = true;
    controls.addEventListener("change", () => {
      dirty = true;
    });
    const resize = new ResizeObserver(() => {
      const w = node.clientWidth,
        h = node.clientHeight;
      if (!w || !h) return;
      const aspect = w / h,
        span = Math.max(3.65, 5.85 / aspect);
      camera.left = (-span * aspect) / 2;
      camera.right = (span * aspect) / 2;
      camera.top = span / 2;
      camera.bottom = -span / 2;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
      dirty = true;
    });
    resize.observe(node);
    let seen: Props | undefined,
      last = performance.now(),
      frame = 0,
      moving = true;
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const loop = (now: number) => {
      const next = update.current;
      if (seen?.reset !== next.reset) reset();
      if (dirty || moving || seen !== next) {
        moving = articulate(next, Math.min(0.05, (now - last) / 1000), motion.matches || !seen);
        renderer.render(scene, camera);
        dirty = false;
      }
      seen = next;
      last = now;
      frame = requestAnimationFrame(loop);
    };
    frame = requestAnimationFrame(loop);
    return () => {
      cancelAnimationFrame(frame);
      resize.disconnect();
      controls.dispose();
      const dispose = (object: T.Object3D) => {
        if (object instanceof T.Mesh) {
          object.geometry.dispose();
          if (object.material instanceof T.Material) object.material.dispose();
        }
      };
      scene.traverse(dispose);
      studio.traverse(dispose);
      env.dispose();
      pmrem.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, []);
  return (
    <div
      className="robot-canvas"
      ref={host}
      aria-label="Interactive 3D robotic arm with two liquid vessels"
    >
      {unavailable && (
        <>
          <img src="/hebbian-camera.webp" alt="Robotic arm and laboratory vessels" />
          <span className="webgl-note mono">STATIC VIEW · WEBGL UNAVAILABLE</span>
        </>
      )}
    </div>
  );
}
