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

#ifndef __vtkSlicerCircleRepresentation2D_h
#define __vtkSlicerCircleRepresentation2D_h

#include "vtkSlicerCircleModuleVTKWidgetsExport.h"

// Markups VTKWidgets includes
#include "vtkSlicerMarkupsWidgetRepresentation2D.h"

// VTK includes
#include <vtkSmartPointer.h>

//------------------------------------------------------------------------------
class vtkActor2D;
class vtkLineSource;
class vtkPolyDataMapper2D;
class vtkRegularPolygonSource;
class vtkSampleImplicitFunctionFilter;
class vtkTransformPolyDataFilter;

/**
 * @class   vtkSlicerCircleRepresentation2D
 * @brief   Default representation for the Circle widget in slice views.
 *
 * Builds the circle (center/radius/normal from the node's control points and
 * Normal) in world coordinates, then reuses the inherited WorldToSliceTransform
 * (kept up to date by the base class for the current slice) via
 * vtkTransformPolyDataFilter to project it to slice display coordinates - the
 * same mechanism vtkSlicerShapeRepresentation2D (SlicerExtraMarkups) uses for its
 * Sphere/Disk/Ring shapes. Also draws a radius line from the center to the radius
 * control point, and repositions the inherited TextActor to show the "radius"
 * measurement (registered on the node) next to the radius control point, in
 * addition to the generic control point glyphs already rendered by the base
 * representation.
 */
class VTK_SLICER_CIRCLE_MODULE_VTKWIDGETS_EXPORT vtkSlicerCircleRepresentation2D : public vtkSlicerMarkupsWidgetRepresentation2D
{
public:
  static vtkSlicerCircleRepresentation2D* New();
  vtkTypeMacro(vtkSlicerCircleRepresentation2D, vtkSlicerMarkupsWidgetRepresentation2D);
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
  vtkSlicerCircleRepresentation2D();
  ~vtkSlicerCircleRepresentation2D() override;

  void BuildCircleGeometry();

  enum
  {
    CircleResolution = 64
  };

  vtkSmartPointer<vtkRegularPolygonSource> CircleSource;
  vtkSmartPointer<vtkTransformPolyDataFilter> CircleWorldToSliceTransformer;
  vtkSmartPointer<vtkPolyDataMapper2D> CircleMapper;
  vtkSmartPointer<vtkActor2D> CircleActor;

  vtkSmartPointer<vtkLineSource> RadiusSource;
  vtkSmartPointer<vtkTransformPolyDataFilter> RadiusWorldToSliceTransformer;
  vtkSmartPointer<vtkPolyDataMapper2D> RadiusMapper;
  vtkSmartPointer<vtkActor2D> RadiusActor;

  /// Samples the (world-space) CircleSource output against the inherited SlicePlane,
  /// so UpdateFromMRML can hide this representation's actors when the current slice
  /// isn't near the circle's own plane (IsRepresentationIntersectingSlice()).
  vtkSmartPointer<vtkSampleImplicitFunctionFilter> SliceDistance;

private:
  vtkSlicerCircleRepresentation2D(const vtkSlicerCircleRepresentation2D&) = delete;
  void operator=(const vtkSlicerCircleRepresentation2D&) = delete;
};

#endif
