/*==============================================================================

 Distributed under the OSI-approved BSD 3-Clause License.

  Copyright (c) Oslo University Hospital. All rights reserved.

  Redistribution and use in source and binary forms, with or without
  modification, are permitted provided that the following conditions
  are met:

  * Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

  * Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in the
    documentation and/or other materials provided with the distribution.

  * Neither the name of Oslo University Hospital nor the names
    of Contributors may be used to endorse or promote products derived
    from this software without specific prior written permission.

  THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
  "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
  LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
  A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
  HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
  SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
  LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
  DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
  THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
  (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
  OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkSlicerEllipseRepresentation2D_h
#define __vtkSlicerEllipseRepresentation2D_h

#include "vtkSlicerEllipseModuleVTKWidgetsExport.h"

// Markups VTKWidgets includes
#include "vtkSlicerMarkupsWidgetRepresentation2D.h"

// VTK includes
#include <vtkSmartPointer.h>

//------------------------------------------------------------------------------
class vtkActor2D;
class vtkLineSource;
class vtkPoints;
class vtkPolyData;
class vtkPolyDataMapper2D;
class vtkSampleImplicitFunctionFilter;
class vtkTransformPolyDataFilter;

/**
 * @class   vtkSlicerEllipseRepresentation2D
 * @brief   Default representation for the Ellipse widget in slice views.
 *
 * Builds the ellipse in world coordinates from the node's center and 2 conjugate
 * semi-diameter vectors (control point 1 - center, control point 2 - center;
 * P(t) = center + v1*cos(t) + v2*sin(t)), then reuses the inherited
 * WorldToSliceTransform (kept up to date by the base class for the current slice)
 * via vtkTransformPolyDataFilter to project it to slice display coordinates - same
 * mechanism as vtkSlicerCircleRepresentation2D and vtkSlicerShapeRepresentation2D
 * (SlicerExtraMarkups). vtkRegularPolygonSource can't be reused here since it only
 * produces regular (single-radius) polygons; the ellipse's fixed-topology polydata
 * is built once in the constructor and its point positions recomputed every update.
 * Also draws 2 axis lines (center to each conjugate point) and repositions the
 * inherited TextActor to show the "radius-1"/"radius-2" measurements (registered on
 * the node), in addition to the generic control point glyphs already rendered by
 * the base representation.
 */
class VTK_SLICER_ELLIPSE_MODULE_VTKWIDGETS_EXPORT vtkSlicerEllipseRepresentation2D : public vtkSlicerMarkupsWidgetRepresentation2D
{
public:
  static vtkSlicerEllipseRepresentation2D* New();
  vtkTypeMacro(vtkSlicerEllipseRepresentation2D, vtkSlicerMarkupsWidgetRepresentation2D);
  void PrintSelf(ostream& os, vtkIndent indent) override;

  void UpdateFromMRML(vtkMRMLNode* caller, unsigned long event, void* callData = nullptr) override;

  /// Methods to make this class behave as a vtkProp.
  void GetActors(vtkPropCollection*) override;
  void ReleaseGraphicsResources(vtkWindow*) override;
  int RenderOverlay(vtkViewport* viewport) override;
  int RenderOpaqueGeometry(vtkViewport* viewport) override;
  int RenderTranslucentPolygonalGeometry(vtkViewport* viewport) override;
  vtkTypeBool HasTranslucentPolygonalGeometry() override;

protected:
  vtkSlicerEllipseRepresentation2D();
  ~vtkSlicerEllipseRepresentation2D() override;

  void BuildEllipseGeometry();

  enum
  {
    EllipseResolution = 64
  };

  vtkSmartPointer<vtkPoints> EllipseWorldPoints;
  vtkSmartPointer<vtkPolyData> EllipsePolyData;
  vtkSmartPointer<vtkTransformPolyDataFilter> EllipseWorldToSliceTransformer;
  vtkSmartPointer<vtkPolyDataMapper2D> EllipseMapper;
  vtkSmartPointer<vtkActor2D> EllipseActor;

  vtkSmartPointer<vtkLineSource> Axis1Source;
  vtkSmartPointer<vtkTransformPolyDataFilter> Axis1WorldToSliceTransformer;
  vtkSmartPointer<vtkPolyDataMapper2D> Axis1Mapper;
  vtkSmartPointer<vtkActor2D> Axis1Actor;

  vtkSmartPointer<vtkLineSource> Axis2Source;
  vtkSmartPointer<vtkTransformPolyDataFilter> Axis2WorldToSliceTransformer;
  vtkSmartPointer<vtkPolyDataMapper2D> Axis2Mapper;
  vtkSmartPointer<vtkActor2D> Axis2Actor;

  /// Samples the (world-space) EllipsePolyData against the inherited SlicePlane, so
  /// UpdateFromMRML can hide this representation's actors when the current slice
  /// isn't near the ellipse's own plane (IsRepresentationIntersectingSlice()).
  vtkSmartPointer<vtkSampleImplicitFunctionFilter> SliceDistance;

private:
  vtkSlicerEllipseRepresentation2D(const vtkSlicerEllipseRepresentation2D&) = delete;
  void operator=(const vtkSlicerEllipseRepresentation2D&) = delete;
};

#endif
