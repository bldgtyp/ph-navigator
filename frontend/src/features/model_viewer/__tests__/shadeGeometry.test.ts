import { describe, expect, test } from "vitest";
import { geometryFromFace3D } from "../loaders/geometry";

describe("shade geometry", () => {
  test("builds from the mesh when a ShadeMesh has no boundary or plane", () => {
    const built = geometryFromFace3D({
      boundary: null,
      plane: null,
      area: null,
      mesh: {
        vertices: [
          [0, 0, 0],
          [1, 0, 0],
          [1, 1, 0],
          [0, 1, 0],
        ],
        faces: [
          [0, 1, 2],
          [0, 2, 3],
        ],
      },
    });

    expect(built?.geometry.getAttribute("position").count).toBe(6);
  });
});
