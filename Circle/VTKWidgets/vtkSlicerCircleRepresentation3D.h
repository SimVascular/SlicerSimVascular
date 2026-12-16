/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkSlicerCircleRepresentation3D_h
#define __vtkSlicerCircleRepresentation3D_h

#include "vtkSlicerCircleModuleVTKWidgetsExport.h"

// Markups VTKWidgets includes
#include "vtkSlicerMarkupsWidgetRepresentation3D.h"

// VTK includes
#include <vtkSmartPointer.h>

//------------------------------------------------------------------------------
class vtkActor;
class vtkLineSource;
class vtkPolyDataMapper;
class vtkRegularPolygonSource;

/**
 * @class   vtkSlicerCircleRepresentation3D
 * @brief   Default representation for the Circle widget in 3D views.
 *
 * Renders a circle outline sampled from the vtkMRMLMarkupsCircleNode's 2 control
 * points (center, radius point) and its Normal (captured by vtkSlicerCircleWidget
 * from the view the circle was placed in), plus a radius line from the center to
 * the radius control point, in addition to the generic control point glyphs
 * already rendered by the base representation.
 */
class VTK_SLICER_CIRCLE_MODULE_VTKWIDGETS_EXPORT vtkSlicerCircleRepresentation3D : public vtkSlicerMarkupsWidgetRepresentation3D
{
public:
  static vtkSlicerCircleRepresentation3D* New();
  vtkTypeMacro(vtkSlicerCircleRepresentation3D, vtkSlicerMarkupsWidgetRepresentation3D);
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
  vtkSlicerCircleRepresentation3D();
  ~vtkSlicerCircleRepresentation3D() override;

  void BuildCircleGeometry();

  enum
  {
    CircleResolution = 64
  };

  vtkSmartPointer<vtkRegularPolygonSource> CircleSource;
  vtkSmartPointer<vtkPolyDataMapper> CircleMapper;
  vtkSmartPointer<vtkActor> CircleActor;

  vtkSmartPointer<vtkLineSource> RadiusSource;
  vtkSmartPointer<vtkPolyDataMapper> RadiusMapper;
  vtkSmartPointer<vtkActor> RadiusActor;

private:
  vtkSlicerCircleRepresentation3D(const vtkSlicerCircleRepresentation3D&) = delete;
  void operator=(const vtkSlicerCircleRepresentation3D&) = delete;
};

#endif
